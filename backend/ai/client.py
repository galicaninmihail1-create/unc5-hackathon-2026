import asyncio
import json
import logging
import os
import re
from typing import Any, TypeVar, get_args, get_origin

import httpx
from dotenv import load_dotenv
from gigachat import GigaChat
from gigachat.models import Chat, Messages, MessagesRole
from pydantic import BaseModel, ValidationError

from backend.ai.case_analysis import AnalysisReply
from backend.api.models import CoachAdvice

load_dotenv(override=False)

T = TypeVar("T", bound=BaseModel)
logger = logging.getLogger(__name__)


class AIClientError(Exception):
    """Безопасное исключение без исходных данных запроса."""

    def __init__(self, message: str, status: int = 503, code: str = "ai_unavailable"):
        super().__init__(message)
        self.status = status
        self.code = code


class GigaChatClient:
    """Асинхронный клиент для взаимодействия с GigaChat API."""

    def __init__(self, timeout: float = 45, model: str | None = None) -> None:
        self.timeout = timeout
        self.ca_bundle = (os.getenv("GIGACHAT_CA_BUNDLE_FILE") or "").strip()
        raw_credentials = os.getenv("GIGACHAT_CREDENTIALS")
        if raw_credentials is not None:
            self.credentials = raw_credentials.strip()
            self.use_access_token = False
        else:
            self.credentials = (os.getenv("GIGACHAT_API_KEY") or "").strip()
            self.use_access_token = bool(self.credentials)
        self.base_url = (os.getenv("GIGACHAT_BASE_URL") or "").strip() or None
        self.scope = (os.getenv("GIGACHAT_SCOPE") or "GIGACHAT_API_PERS").strip()
        self.model = model or (os.getenv("GIGACHAT_MODEL") or "GigaChat-2").strip()

        if not self.credentials:
            raise AIClientError("GigaChat не настроен.", 503, "ai_not_configured")

    def _get_sdk_client(self) -> GigaChat:
        """Создает SDK с обязательной проверкой TLS."""
        kwargs: dict[str, Any] = {
            "model": self.model,
            "verify_ssl_certs": True,
            "ca_bundle_file": self.ca_bundle or None,
            "timeout": self.timeout,
            "max_retries": 0,
        }
        if self.use_access_token:
            kwargs["access_token"] = self.credentials
        else:
            kwargs["credentials"] = self.credentials
            kwargs["scope"] = self.scope
        if self.base_url:
            kwargs["base_url"] = self.base_url
        return GigaChat(**kwargs)

    @staticmethod
    def _clean_json_string(raw_text: str) -> str:
        """Очищает ответ модели от markdown-оберток ```json ... ```."""
        cleaned = raw_text.lstrip("\ufeff").strip()
        fenced = re.fullmatch(
            r"```(?:json)?\s*(.*?)\s*```", cleaned, flags=re.IGNORECASE | re.DOTALL
        )
        return fenced.group(1).strip() if fenced else cleaned

    @classmethod
    def _build_simple_schema_hint(cls, schema_cls: type[BaseModel], indent: int = 0) -> str:
        """Формирует компактный, но полный пример JSON со всеми вложенными полями."""
        pad = "  " * indent
        inner_pad = "  " * (indent + 1)
        lines: list[str] = ["{"]

        for name, field in schema_cls.model_fields.items():
            desc = field.description or ""
            annotation = field.annotation
            origin = get_origin(annotation)

            if isinstance(annotation, type) and issubclass(annotation, BaseModel):
                nested = cls._build_simple_schema_hint(annotation, indent + 1)
                lines.append(f'{inner_pad}"{name}": {nested},')
            elif origin is list:
                args = get_args(annotation)
                item_type = args[0] if args else Any
                if isinstance(item_type, type) and issubclass(item_type, BaseModel):
                    nested = cls._build_simple_schema_hint(item_type, indent + 2)
                    lines.append(f'{inner_pad}"{name}": [\n{inner_pad}  {nested}\n{inner_pad}],')
                else:
                    lines.append(f'{inner_pad}"{name}": ["строка 1 ({desc})", "строка 2"],')
            elif annotation is bool:
                lines.append(f'{inner_pad}"{name}": true,')
            elif annotation is int:
                lines.append(f'{inner_pad}"{name}": 1,')
            elif annotation is float:
                lines.append(f'{inner_pad}"{name}": 0.5,')
            else:
                lines.append(f'{inner_pad}"{name}": "строка ({desc})",')

        lines.append(f"{pad}}}")
        return "\n".join(lines)

    async def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.7,
    ) -> str:
        try:
            reply = await self.generate_reply(system_prompt, user_prompt, temperature)
        except AIClientError as exc:
            if exc.code == "ai_preflight_timeout":
                raise AIClientError("ИИ не ответил вовремя.", 504, "ai_timeout") from None
            if exc.code == "ai_connect_failed":
                raise AIClientError("ИИ-сервис временно недоступен.") from None
            raise
        if reply.invalid:
            raise AIClientError("Некорректный ответ ИИ.", 502, "ai_invalid_response")
        return reply.text

    async def generate_reply(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.3,
        *,
        max_chars: int = 100_000,
    ) -> AnalysisReply:
        """Return response text and actual SDK usage when present."""
        payload = Chat(
            model=self.model,
            messages=[
                Messages(role=MessagesRole.SYSTEM, content=system_prompt),
                Messages(role=MessagesRole.USER, content=user_prompt),
            ],
            temperature=temperature,
            max_tokens=2500,
        )

        try:
            async with asyncio.timeout(self.timeout), self._get_sdk_client() as client:
                response = await client.achat(payload)
                usage = getattr(response, "usage", None)
                counts = []
                for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    value = getattr(usage, key, None)
                    counts.append(value if type(value) is int and 0 <= value <= 2**31 - 1 else None)
                if not response.choices:
                    return AnalysisReply("", *counts, invalid=True)
                choice = response.choices[0]
                text = getattr(choice.message, "content", None)
                reason = getattr(choice.finish_reason, "value", choice.finish_reason)
                if reason not in (None, "stop") or (
                    not isinstance(text, str) or not text.strip() or len(text) > max_chars
                ):
                    return AnalysisReply("", *counts, invalid=True)
                return AnalysisReply(text, *counts)
        except AIClientError:
            raise
        except (httpx.ConnectTimeout, httpx.PoolTimeout):
            raise AIClientError("ИИ не ответил вовремя.", 504, "ai_preflight_timeout") from None
        except httpx.ConnectError:
            raise AIClientError(
                "Соединение с ИИ не установлено.", 503, "ai_connect_failed"
            ) from None
        except (TimeoutError, httpx.TimeoutException):
            raise AIClientError("ИИ не ответил вовремя.", 504, "ai_timeout") from None
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            if status is None:
                status = getattr(getattr(exc, "response", None), "status_code", None)
            if status == 429:
                raise AIClientError("Лимит ИИ исчерпан.", 429, "ai_rate_limited") from None
            if status in (408, 504):
                raise AIClientError("ИИ не ответил вовремя.", 504, "ai_timeout") from None
            if "CERTIFICATE_VERIFY_FAILED" in str(exc) or "SSL" in type(exc).__name__.upper():
                raise AIClientError(
                    "Ошибка проверки TLS-сертификата ИИ.", 503, "ai_connect_failed"
                ) from None
            raise AIClientError("ИИ-сервис временно недоступен.") from None

    @staticmethod
    def _coach_text_fallback(data: object) -> CoachAdvice | None:
        """Recover textual advice only; never recover an unvalidated draft."""
        parts: list[str] = []
        if isinstance(data, str):
            parts.append(data)
        elif isinstance(data, dict):
            for key in (
                "summary",
                "recommendations",
                "questions",
                "warnings",
                "coach_explanation",
                "clarifying_questions",
                "answer",
                "text",
                "advice",
            ):
                value = data.get(key)
                if isinstance(value, str):
                    parts.append(value)
                elif isinstance(value, list):
                    parts.extend(item for item in value if isinstance(item, str))
        summary = "\n\n".join(part.strip() for part in parts if part.strip())
        if not any(char.isalpha() for char in summary[:10000]):
            return None
        return CoachAdvice.model_validate(
            {
                "summary": summary[:10000],
                "recommendations": [],
                "questions": [],
                "warnings": [],
                "draft": None,
            }
        )

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[T],
        temperature: float = 0.3,
    ) -> T:
        """
        Генерирует ответ и валидирует его через Pydantic-схему.
        """
        schema_hint = json.dumps(response_schema.model_json_schema(), ensure_ascii=False)
        enforced_system_prompt = (
            f"{system_prompt}\n\n"
            "Ответь СТРОГО в формате валидного JSON без лишнего текста до или после. "
            f"Используй строго указанные имена ключей и типы данных:\n{schema_hint}"
        )

        raw_response = await self.generate_text(
            system_prompt=enforced_system_prompt,
            user_prompt=user_prompt,
            temperature=temperature,
        )

        cleaned_json = self._clean_json_string(raw_response)

        try:
            data = json.loads(cleaned_json)
        except json.JSONDecodeError as exc:
            logger.warning("GigaChat invalid JSON: line=%d column=%d", exc.lineno, exc.colno)
            # Do not reinterpret broken JSON or incomplete code as advice.
            if response_schema is CoachAdvice and not cleaned_json.startswith(
                ("{", "[", '"', "\x60")
            ):
                fallback = self._coach_text_fallback(cleaned_json)
                if fallback is not None:
                    logger.info("GigaChat using text-only advice")
                    return response_schema.model_validate(fallback.model_dump())
            raise AIClientError(
                "ИИ вернул некорректный JSON. Повторите запрос.", 502, "ai_invalid_response"
            ) from None

        try:
            return response_schema.model_validate(data)
        except ValidationError as exc:
            # Never log field values, unknown field names, messages or input.
            known_types = {
                "missing",
                "extra_forbidden",
                "string_type",
                "string_too_long",
                "string_too_short",
                "list_type",
                "dict_type",
                "model_type",
                "too_long",
            }
            counts: dict[str, int] = {}
            for error in exc.errors(include_input=False, include_context=False, include_url=False):
                kind = error["type"] if error["type"] in known_types else "other"
                counts[kind] = counts.get(kind, 0) + 1
            logger.warning("GigaChat schema validation failed: categories=%s", counts)
            if response_schema is CoachAdvice:
                fallback = self._coach_text_fallback(data)
                if fallback is not None:
                    logger.info("GigaChat using text-only advice; draft discarded")
                    return response_schema.model_validate(fallback.model_dump())
            raise AIClientError(
                "Ответ ИИ не соответствует формату рекомендаций. Повторите запрос.",
                502,
                "ai_invalid_response",
            ) from None

import asyncio
import json
import logging
import os
import re
from typing import Any, Type, TypeVar, get_args, get_origin

from dotenv import load_dotenv
from gigachat import GigaChat
import httpx
from gigachat.models import Chat, Messages, MessagesRole
from pydantic import BaseModel, ValidationError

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

    def __init__(self, timeout: float = 45) -> None:
        self.timeout = timeout
        self.ca_bundle = (os.getenv("GIGACHAT_CA_BUNDLE_FILE") or "").strip()
        self.credentials = (os.getenv("GIGACHAT_CREDENTIALS") or "").strip()
        self.scope = (os.getenv("GIGACHAT_SCOPE") or "GIGACHAT_API_PERS").strip()
        self.model = (os.getenv("GIGACHAT_MODEL") or "GigaChat-2").strip()

        if not self.credentials:
            raise AIClientError("GigaChat не настроен.", 503, "ai_not_configured")

    def _get_sdk_client(self) -> GigaChat:
        """Создает SDK с обязательной проверкой TLS."""
        return GigaChat(
            credentials=self.credentials,
            scope=self.scope,
            model=self.model,
            verify_ssl_certs=True,
            ca_bundle_file=self.ca_bundle or None,
            timeout=self.timeout,
        )

    @staticmethod
    def _clean_json_string(raw_text: str) -> str:
        """Очищает ответ модели от markdown-оберток ```json ... ```."""
        cleaned = raw_text.lstrip("\ufeff").strip()
        fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", cleaned, flags=re.IGNORECASE | re.DOTALL)
        return fenced.group(1).strip() if fenced else cleaned

    @classmethod
    def _build_simple_schema_hint(
        cls, schema_cls: Type[BaseModel], indent: int = 0
    ) -> str:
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
                    lines.append(
                        f'{inner_pad}"{name}": [\n{inner_pad}  {nested}\n{inner_pad}],'
                    )
                else:
                    lines.append(
                        f'{inner_pad}"{name}": ["строка 1 ({desc})", "строка 2"],'
                    )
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
        """Генерирует обычный текстовый ответ."""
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
                if not response.choices:
                    raise AIClientError("Некорректный ответ ИИ.", 502, "ai_invalid_response")

                choice = response.choices[0]
                text = getattr(choice.message, "content", None)
                reason = getattr(choice.finish_reason, "value", choice.finish_reason)
                if reason == "length":
                    raise AIClientError("Ответ ИИ обрезан по лимиту. Уточните или сократите запрос.", 502, "ai_invalid_response")
                if reason not in (None, "stop"):
                    logger.warning("GigaChat response rejected: unexpected finish reason")
                    raise AIClientError("ИИ не завершил текстовый ответ.", 502, "ai_invalid_response")
                if not isinstance(text, str) or not text.strip() or len(text) > 100000:
                    logger.warning("GigaChat response rejected: invalid message content")
                    raise AIClientError("ИИ вернул пустой или недопустимый текст.", 502, "ai_invalid_response")

                return text
        except AIClientError:
            raise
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
            raise AIClientError("ИИ-сервис временно недоступен.") from None

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: Type[T],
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
            data: dict[str, Any] = json.loads(cleaned_json)
            return response_schema.model_validate(data)
        except json.JSONDecodeError:
            logger.warning("GigaChat response rejected: invalid JSON")
            raise AIClientError("ИИ вернул некорректный JSON. Повторите запрос.", 502, "ai_invalid_response") from None
        except ValidationError:
            logger.warning("GigaChat response rejected: schema validation failed")
            raise AIClientError("Ответ ИИ не соответствует формату рекомендаций. Повторите запрос.", 502, "ai_invalid_response") from None

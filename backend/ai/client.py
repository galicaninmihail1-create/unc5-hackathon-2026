import json
import os
import re
from typing import Any, Type, TypeVar, get_args, get_origin

from dotenv import load_dotenv
from gigachat import GigaChat
from gigachat.exceptions import GigaChatException
from gigachat.models import Chat, Messages, MessagesRole
from pydantic import BaseModel, ValidationError

load_dotenv()

T = TypeVar("T", bound=BaseModel)


class AIClientError(Exception):
    """Базовое исключение для ошибок AI-модуля."""


class GigaChatClient:
    """Асинхронный клиент для взаимодействия с GigaChat API."""

    def __init__(self) -> None:
        self.credentials = (os.getenv("GIGACHAT_CREDENTIALS") or "").strip()
        self.scope = (os.getenv("GIGACHAT_SCOPE") or "GIGACHAT_API_PERS").strip()
        self.model = (os.getenv("GIGACHAT_MODEL") or "GigaChat-2").strip()

        if not self.credentials:
            raise ValueError(
                "Не задан GIGACHAT_CREDENTIALS в переменных окружения (.env)"
            )

    def _get_sdk_client(self) -> GigaChat:
        """Создает экземпляр SDK с отключенной проверкой SSL для хакатона."""
        return GigaChat(
            credentials=self.credentials,
            scope=self.scope,
            model=self.model,
            verify_ssl_certs=False,
            timeout=60.0,
        )

    @staticmethod
    def _clean_json_string(raw_text: str) -> str:
        """Очищает ответ модели от markdown-оберток ```json ... ```."""
        cleaned = re.sub(r"^```(?:json)?\s*", "", raw_text.strip())
        cleaned = re.sub(r"\s*```$", "", cleaned)
        return cleaned.strip()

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
        )

        try:
            async with self._get_sdk_client() as client:
                response = await client.achat(payload)
                if not response.choices:
                    raise AIClientError("GigaChat вернул пустой список ответов.")

                text = response.choices[0].message.content
                if not text:
                    raise AIClientError("GigaChat вернул пустой текст ответа.")

                return text
        except GigaChatException as exc:
            raise AIClientError(f"Ошибка API GigaChat: {exc}") from exc
        except AIClientError:
            raise
        except Exception as exc:
            raise AIClientError(
                f"Непредвиденная ошибка при запросе к ИИ: {exc}"
            ) from exc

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
        schema_hint = self._build_simple_schema_hint(response_schema)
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
        except (json.JSONDecodeError, ValidationError) as exc:
            raise AIClientError(
                f"Не удалось распарсить ответ нейросети в нужную структуру: {exc}\n"
                f"Сырой ответ: {raw_response}"
            ) from exc

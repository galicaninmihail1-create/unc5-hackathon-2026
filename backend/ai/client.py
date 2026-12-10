import json
import os
import re
import types
from enum import Enum
from typing import (
    Any,
    Literal,
    Type,
    TypeVar,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)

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
        self.model = (os.getenv("GIGACHAT_MODEL") or "GigaChat-3-Ultra").strip()

        # Проверка SSL включена по умолчанию. Отключать её следует только
        # в доверенной тестовой среде.
        verify_ssl_value = os.getenv("GIGACHAT_VERIFY_SSL_CERTS", "true")
        self.verify_ssl_certs = verify_ssl_value.strip().lower() not in {
            "0", "false", "no", "off"
        }

        if not self.credentials:
            raise ValueError(
                "Не задан GIGACHAT_CREDENTIALS в переменных окружения (.env)"
            )

    def _get_sdk_client(self) -> GigaChat:
        """Создает экземпляр SDK GigaChat."""
        return GigaChat(
            credentials=self.credentials,
            scope=self.scope,
            model=self.model,
            verify_ssl_certs=self.verify_ssl_certs,
            timeout=90.0,
        )

    @staticmethod
    def _clean_json_string(raw_text: str) -> str:
        """Удаляет Markdown-обертку и извлекает JSON из ответа модели."""
        cleaned = raw_text.strip()
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)

        # Иногда модель добавляет текст до или после JSON.
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            cleaned = cleaned[start : end + 1]

        return cleaned.strip()

    @classmethod
    def _example_value(
        cls,
        annotation: Any,
        description: str = "",
        depth: int = 0,
    ) -> Any:
        """Строит JSON-сериализуемый пример значения по аннотации типа."""
        if depth > 8:
            return None

        origin = get_origin(annotation)
        args = get_args(annotation)

        if origin is Literal:
            return args[0] if args else None

        if origin in (Union, types.UnionType):
            non_none_args = [arg for arg in args if arg is not type(None)]
            if not non_none_args:
                return None
            return cls._example_value(non_none_args[0], description, depth + 1)

        if origin is list:
            item_type = args[0] if args else Any
            return [cls._example_value(item_type, description, depth + 1)]

        if origin is dict:
            value_type = args[1] if len(args) > 1 else Any
            return {"ключ": cls._example_value(value_type, description, depth + 1)}

        if origin is set:
            item_type = args[0] if args else Any
            return [cls._example_value(item_type, description, depth + 1)]

        if annotation is Any:
            return "пример"

        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            return cls._build_example_dict(annotation, depth + 1)

        if isinstance(annotation, type) and issubclass(annotation, Enum):
            members = list(annotation)
            return members[0].value if members else None

        if annotation is str:
            return f"строка ({description})" if description else "пример строки"
        if annotation is bool:
            return True
        if annotation is int:
            return 0
        if annotation is float:
            return 0.0

        return None

    @classmethod
    def _build_example_dict(
        cls,
        schema_cls: Type[BaseModel],
        depth: int = 0,
    ) -> dict[str, Any]:
        """Формирует пример объекта для Pydantic-модели."""
        if depth > 8:
            return {}

        try:
            type_hints = get_type_hints(schema_cls)
        except (NameError, TypeError):
            type_hints = {}

        result: dict[str, Any] = {}
        for name, field in schema_cls.model_fields.items():
            annotation = type_hints.get(name, field.annotation)
            result[name] = cls._example_value(
                annotation,
                field.description or "",
                depth + 1,
            )
        return result

    @classmethod
    def _build_simple_schema_hint(
        cls,
        schema_cls: Type[BaseModel],
        indent: int = 0,
    ) -> str:
        """Формирует валидный JSON-пример со всеми полями модели."""
        example = cls._build_example_dict(schema_cls)
        return json.dumps(example, ensure_ascii=False, indent=2)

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
                if not text or not text.strip():
                    raise AIClientError("GigaChat вернул пустой текст ответа.")

                return text.strip()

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
        max_retries: int = 2,
    ) -> T:
        """
        Генерирует ответ и валидирует его через Pydantic-схему.
        При ошибке структуры JSON выполняет повторную попытку.
        """
        if max_retries < 1:
            raise ValueError("max_retries должен быть не меньше 1.")

        if not isinstance(response_schema, type) or not issubclass(
            response_schema, BaseModel
        ):
            raise TypeError("response_schema должен быть классом Pydantic BaseModel.")

        schema_hint = self._build_simple_schema_hint(response_schema)
        enforced_system_prompt = (
            f"{system_prompt}\n\n"
            "Ответь СТРОГО в формате валидного JSON без лишнего текста до или после. "
            "Обязательно сохрани точные названия всех ключей из примера ниже. "
            "Соблюдай типы значений:\n"
            f"{schema_hint}"
        )

        last_error: Exception | None = None
        last_raw_response = ""

        for _attempt in range(max_retries):
            raw_response = await self.generate_text(
                system_prompt=enforced_system_prompt,
                user_prompt=user_prompt,
                temperature=temperature,
            )
            last_raw_response = raw_response
            cleaned_json = self._clean_json_string(raw_response)

            try:
                data = json.loads(cleaned_json)
                if not isinstance(data, dict):
                    raise ValueError("Корневое значение JSON должно быть объектом.")
                return response_schema.model_validate(data)
            except (json.JSONDecodeError, ValidationError, ValueError) as exc:
                last_error = exc

        raise AIClientError(
            "Не удалось получить ответ в требуемой структуре "
            f"после {max_retries} попыток: {last_error}\n"
            f"Сырой ответ: {last_raw_response}"
        ) from last_error

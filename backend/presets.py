"""System prompt templates shared by the panel and the owner's Telegram commands."""
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.providers import Problem


class Template(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    field: Literal["secretary_prompt", "owner_prompt", "prompt", "admin_prompt"]
    name: str = Field(min_length=1, max_length=48)
    text: str = Field(min_length=1, max_length=8000)

    @field_validator("name")
    @classmethod
    def single_line(cls, name):
        if not name.isprintable() or "/" in name:
            raise ValueError("Invalid template name")
        return " ".join(name.split())


class Presets:
    def __init__(self, store):
        self.db = store.db
        self.cipher = store.cipher
        self.db.execute('''CREATE TABLE IF NOT EXISTS prompt_templates (
            id INTEGER PRIMARY KEY AUTOINCREMENT, data BLOB NOT NULL
        )''')

    def items(self):
        for row in self.db.execute("SELECT id, data FROM prompt_templates ORDER BY id"):
            yield {"id": f"u{row[0]}", **json.loads(self.cipher.decrypt(row[1]))}

    def save(self, template, key=None):
        with self.db:
            items = [item for item in self.items() if item["field"] == template.field]
            if key is not None and not any(item["id"] == key for item in items):
                raise Problem("Шаблон не найден в этом разделе.")
            if any(item["id"] != key and item["name"].casefold() == template.name.casefold()
                   for item in items):
                raise Problem("В этом разделе уже есть шаблон с таким названием.")
            data = self.cipher.encrypt(template.model_dump_json().encode())
            if key is None:
                row = self.db.execute("INSERT INTO prompt_templates(data) VALUES (?)", (data,))
                key = f"u{row.lastrowid}"
            else:
                self.db.execute("UPDATE prompt_templates SET data=? WHERE 'u' || id = ?", (data, key))
            return {"id": key, **template.model_dump()}

    def remove(self, key):
        with self.db:
            if not self.db.execute("DELETE FROM prompt_templates WHERE 'u' || id = ?", (key,)).rowcount:
                raise Problem("Шаблон не найден.")

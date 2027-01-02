import { useEffect, useState } from "react";
import { BookOpen, Eraser, RefreshCw, Save, Users } from "lucide-react";
import { api, Config, Notify } from "./api";
import { PresetDialog } from "./presets";

type Contact = { uid: string; name: string; prompt: string };
type Target = { target: string; label: string };

export function ContactSettings({ notify }: { notify: Notify }) {
  const [people, setPeople] = useState<Contact[]>([]);
  const [uid, choose] = useState("");
  const [text, edit] = useState("");
  const [library, show] = useState(false);
  const [busy, wait] = useState(true);
  const person = people.find((item) => item.uid === uid);
  const changed = person && text.trim() !== person.prompt;

  async function load() {
    wait(true);
    try {
      const contacts = await api<Contact[]>("contacts");
      setPeople(contacts);
      choose("");
      edit("");
    } catch (e) {
      notify((e as Error).message, true);
    } finally {
      wait(false);
    }
  }
  useEffect(() => {
    void load();
  }, []);

  async function save(prompt: string) {
    if (
      !person ||
      !confirm(
        "Применить новый стиль и очистить память секретаря только для этого собеседника?",
      )
    )
      return;
    wait(true);
    try {
      await api("contacts", { uid, prompt, previous: person.prompt });
      setPeople(
        people.map((item) => (item.uid === uid ? { ...item, prompt } : item)),
      );
      edit(prompt);
      notify(
        prompt ? "Личный промпт сохранён" : "Секретарь использует общий промпт",
      );
    } catch (e) {
      notify((e as Error).message, true);
    } finally {
      wait(false);
    }
  }
  function discard() {
    return (
      !changed || confirm("Отменить несохранённые изменения личного промпта?")
    );
  }

  return (
    <section className="card">
      <h2>
        <Users /> Ответы от моего имени
      </h2>
      <p>
        Здесь можно заменить общий промпт секретаря для одного собеседника. Это
        действует только в переписке с вашим аккаунтом. В чатах с самим ботом и
        в группах стиль останется прежним.
      </p>
      <fieldset disabled={busy}>
        {people.length ? (
          <label>
            Собеседник
            <select
              value={uid}
              onChange={(e) => {
                if (!discard()) return;
                choose(e.target.value);
                edit(
                  people.find((item) => item.uid === e.target.value)?.prompt ||
                    "",
                );
              }}
            >
              <option value="">Выберите собеседника</option>
              {people.map((item) => (
                <option key={item.uid} value={item.uid}>
                  {item.name} · {item.uid}
                  {item.prompt ? " · личный стиль" : ""}
                </option>
              ))}
            </select>
          </label>
        ) : (
          <p>
            {busy
              ? "Загружаем список…"
              : "Список появится, когда вам напишут при подключённом секретаре с правом ответа."}
          </p>
        )}
        <div className="actions">
          <button className="soft" onClick={() => discard() && void load()}>
            <RefreshCw /> Обновить список
          </button>
          {person && (
            <button className="soft" onClick={() => show(true)}>
              <BookOpen /> Мои шаблоны
            </button>
          )}
        </div>
        {person && (
          <>
            <label>
              Личный промпт секретаря
              <textarea
                rows={5}
                maxLength={8000}
                value={text}
                onChange={(e) => edit(e.target.value)}
                placeholder="Как отвечать этому человеку от вашего имени"
              />
            </label>
            <small>
              При смене стиля секретарь забудет предыдущий контекст этого
              диалога.
            </small>
            <div className="actions">
              <button
                className="primary"
                disabled={!changed || !text.trim()}
                onClick={() => save(text.trim())}
              >
                <Save /> Сохранить стиль
              </button>
              {person.prompt && (
                <button className="soft" onClick={() => save("")}>
                  Вернуть общий промпт
                </button>
              )}
            </div>
          </>
        )}
      </fieldset>
      {library && (
        <PresetDialog
          field="secretary_prompt"
          label="Ответы от моего имени"
          text={text}
          close={() => show(false)}
          insert={(next) => {
            edit(next);
            show(false);
          }}
        />
      )}
    </section>
  );
}

const scopes: Target[] = [
  { target: "private", label: "Все личные чаты с ботом" },
  { target: "group", label: "Все группы" },
  { target: "business", label: "Все диалоги секретаря" },
  { target: "all", label: "Вся память бота" },
];
const timers = [
  ["private_hours", "Личные чаты с ботом"],
  ["group_hours", "Ветки в группах"],
  ["business_hours", "Диалоги секретаря"],
] as const;

function limits({
  context,
  context_chars,
  private_hours,
  group_hours,
  business_hours,
}: Config) {
  return { context, context_chars, private_hours, group_hours, business_hours };
}

type MemoryProps = {
  cfg: Config;
  notify: Notify;
  refresh: () => Promise<void>;
};

export function MemorySettings({ cfg, notify, refresh }: MemoryProps) {
  const [draft, set] = useState(() => limits(cfg));
  const [base, baseline] = useState(() => limits(cfg));
  const [busy, wait] = useState(false);
  const [channels, list] = useState<Target[]>([]);
  const [target, select] = useState("");
  const conflict = JSON.stringify(base) !== JSON.stringify(limits(cfg));

  async function load() {
    try {
      list(await api<Target[]>("context"));
      select("");
    } catch (e) {
      notify((e as Error).message, true);
    }
  }
  useEffect(() => {
    void load();
  }, []);

  async function save() {
    const shorter = timers.some(
      ([key]) => draft[key] && (!base[key] || draft[key] < base[key]),
    );
    if (
      (shorter ||
        draft.context < base.context ||
        draft.context_chars < base.context_chars) &&
      !confirm(
        "Сразу удалить историю сверх новых лимитов? Восстановить её нельзя.",
      )
    )
      return;
    wait(true);
    try {
      await api("context/settings", { ...draft, previous: base });
      baseline(draft);
      await refresh();
      await load();
      notify("Настройки памяти сохранены");
    } catch (e) {
      notify((e as Error).message, true);
    } finally {
      wait(false);
    }
  }

  async function clear() {
    const item = [...scopes, ...channels].find(
      (item) => item.target === target,
    );
    if (
      !item ||
      !confirm(
        "Очистить контекст для «" + item.label + "»? Восстановить его нельзя.",
      )
    )
      return;
    wait(true);
    try {
      await api("context/clear", { target });
      await load();
      notify("Выбранный контекст очищен");
    } catch (e) {
      notify((e as Error).message, true);
    } finally {
      wait(false);
    }
  }

  return (
    <section className="card">
      <h2>
        <Eraser /> Память бота
      </h2>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <fieldset disabled={busy}>
          <div className="grid">
            <label>
              Пар вопрос–ответ
              <input
                type="number"
                required
                min={0}
                max={40}
                value={draft.context}
                onChange={(e) => set({ ...draft, context: +e.target.value })}
              />
            </label>
            <label>
              Символов в истории
              <input
                type="number"
                required
                min={500}
                max={200000}
                value={draft.context_chars}
                onChange={(e) =>
                  set({ ...draft, context_chars: +e.target.value })
                }
              />
            </label>
          </div>
          <small>
            Для каждого диалога или ветки сохраняются последние целые пары в
            пределах обоих лимитов. Если одна пара длиннее лимита символов, бот
            пропустит её и сохранит прежнюю историю. Укажите 0 пар, чтобы
            отключить память.
          </small>
          <h2 className="more">Очистка после паузы</h2>
          <small>Укажите срок в часах. 0 отключает очистку по времени.</small>
          <div className="grid">
            {timers.map(([key, label]) => (
              <label key={key}>
                {label}, ч
                <input
                  type="number"
                  required
                  min={0}
                  max={8760}
                  value={draft[key]}
                  onChange={(e) => set({ ...draft, [key]: +e.target.value })}
                />
              </label>
            ))}
          </div>
          {conflict && (
            <div className="warning">
              Настройки памяти изменились в другом окне.{" "}
              <button
                type="button"
                className="soft"
                onClick={() => {
                  baseline(limits(cfg));
                  set(limits(cfg));
                }}
              >
                Загрузить изменения
              </button>
            </div>
          )}
          <div className="actions">
            <button className="primary" disabled={conflict}>
              <Save /> Сохранить настройки памяти
            </button>
          </div>
        </fieldset>
      </form>
      <fieldset className="more" disabled={busy}>
        <h2>Очистить вручную</h2>
        <p>
          Очистка удалит историю из памяти бота. Сообщения в Telegram, промпты и
          кэш провайдера сохранятся.
        </p>
        <label>
          Что очистить
          <select value={target} onChange={(e) => select(e.target.value)}>
            <option value="">Выберите диалог или категорию</option>
            <optgroup label="Категории">
              {scopes.map((item) => (
                <option key={item.target} value={item.target}>
                  {item.label}
                </option>
              ))}
            </optgroup>
            {!!channels.length && (
              <optgroup label="Отдельный диалог или тема">
                {channels.map((item) => (
                  <option key={item.target} value={item.target}>
                    {item.label}
                  </option>
                ))}
              </optgroup>
            )}
          </select>
        </label>
        <small>
          В личке доступна команда /clear. В группе владелец может очистить тему
          командой /clear@{cfg.username || "имя_бота"}.
        </small>
        <div className="actions">
          <button className="soft red" disabled={!target} onClick={clear}>
            Очистить контекст
          </button>
          <button className="soft" onClick={load}>
            <RefreshCw /> Обновить список
          </button>
        </div>
      </fieldset>
    </section>
  );
}

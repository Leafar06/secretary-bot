import { useState, useEffect } from "react";
import {
  Bot,
  Send,
  BrainCircuit,
  RefreshCw,
  ShieldCheck,
  ClipboardList,
} from "lucide-react";
import { api, Config, State } from "./api";
import "./administrator.css";

type Sources = Config["admin_sources"];

export function Toggle({
  title,
  hint,
  checked,
  change,
}: {
  title: string;
  hint: string;
  checked: boolean;
  change: (value: boolean) => void;
}) {
  return (
    <label className="admin-toggle">
      <span>
        {title}
        <small>{hint}</small>
      </span>
      <input
        type="checkbox"
        role="switch"
        aria-label={title}
        checked={checked}
        onChange={(e) => change(e.target.checked)}
      />
    </label>
  );
}

export function AdminSettings({
  state,
  draft,
  set,
}: {
  state: State;
  draft: Config;
  set: (next: Config) => void;
}) {
  const cfg = state.config;
  const ready = state.hasToken && state.status === "on" && !state.pairing;
  const active = ready && cfg.admin_enabled;
  return (
    <>
      <h2>
        <Bot />
        Бот-администратор
        <span className={active ? "status green" : "status"}>
          <i />
          {active ? "Включён" : cfg.admin_enabled ? "Нет связи" : "Выключен"}
        </span>
      </h2>
      <p className="admin-owner">
        <ShieldCheck />
        Только в личном чате владельца
        {cfg.owner_username ? " @" + cfg.owner_username : ""}
      </p>
      <div className="admin-links">
        <a href="#telegram">
          <Send />
          {ready
            ? "@" + cfg.username
            : state.pairing
              ? "Подтвердить привязку"
              : state.hasToken
                ? "Проверить бота"
                : "Подключить Telegram"}
        </a>
        <a href="#ai">
          <BrainCircuit />
          {state.hasKey ? cfg.model : "Подключить нейросеть"}
        </a>
      </div>
      <Toggle
        title="Включить администратора"
        hint="Сводки по команде работают без API-ключа."
        checked={draft.admin_enabled}
        change={(admin_enabled) => set({ ...draft, admin_enabled })}
      />
      <label>
        Данные для ответов
        <select
          value={draft.admin_sources}
          onChange={(e) =>
            set({ ...draft, admin_sources: e.target.value as Sources })
          }
        >
          <option value="all">Сервер и Docker</option>
          <option value="server">Только сервер</option>
          <option value="docker">Только Docker</option>
        </select>
      </label>
      <Toggle
        title="Разбирать вопросы с нейросетью"
        hint="Провайдер получит вопрос и выбранную сводку. Для Docker это имена контейнеров и счётчики ошибок, для сервера — показатели нагрузки и статус API. Действуют общие лимиты."
        checked={draft.admin_ai}
        change={(admin_ai) =>
          set({
            ...draft,
            admin_ai,
            admin_private: admin_ai && draft.admin_private,
          })
        }
      />
      {draft.admin_ai && (
        <>
          {!state.hasKey && (
            <small className="hint">
              Пока ключ не добавлен, бот сможет показать только сводку.
            </small>
          )}
          <Toggle
            title="Отвечать без команды"
            hint="Каждое ваше обычное сообщение в личке будет вопросом о сервере. Для разговора с секретарём используйте /ask."
            checked={draft.admin_private}
            change={(admin_private) => set({ ...draft, admin_private })}
          />
        </>
      )}
    </>
  );
}

export function ReportPreview({ source }: { source: Sources }) {
  const [generation, reload] = useState(0);
  const [text, show] = useState("");
  const [error, fail] = useState("");
  useEffect(() => {
    let active = true;
    show("");
    fail("");
    api<{ text: string }>("admin/report?source=" + source)
      .then((result) => {
        if (active) show(result.text);
      })
      .catch((e) => {
        if (active) fail(e.message);
      });
    return () => {
      active = false;
    };
  }, [source, generation]);
  return (
    <div className="admin-side">
      <section className="card">
        <h2>
          <ClipboardList />
          Сводка по /admin
          <button
            className="reload"
            type="button"
            aria-label="Обновить сводку"
            disabled={!text && !error}
            onClick={() => reload(generation + 1)}
          >
            <RefreshCw />
          </button>
        </h2>
        <small>
          Предпросмотр по текущему выбору. Данные остаются в панели.
        </small>
        <div className="report-text" role="status">
          {error || text || "Собираем показатели…"}
        </div>
      </section>
      <section className="card admin-commands">
        <h2>
          <Send />
          Команды в Telegram
        </h2>
        <p>
          <code>/admin</code> Выбранная сводка
        </p>
        {source !== "docker" && (
          <p>
            <code>/server</code> Состояние сервера
          </p>
        )}
        {source !== "server" && (
          <p>
            <code>/docker</code> Список контейнеров
          </p>
        )}
        <p>
          <code>/admin вопрос</code> Разбор нейросетью
        </p>
        <p>
          <code>/diagnose</code> Диагностика по выбранным источникам
        </p>
        <small>
          Например, «/admin Где сейчас самая большая нагрузка?» Каждый запрос
          использует свежие показатели. Бот не выполняет команды на сервере.
        </small>
      </section>
    </div>
  );
}

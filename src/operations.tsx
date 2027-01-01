import { useState } from "react";
import {
  Activity,
  GitBranch,
  HardDrive,
  LoaderCircle,
  RefreshCw,
  Sparkles,
  Wrench,
  ShieldCheck,
} from "lucide-react";
import { api, Notify, State } from "./api";
import "./operations.css";

const when = (t: number | null) =>
  t ? new Date(t * 1000).toLocaleString("ru-RU") : "—";
const size = (bytes: number) =>
  (bytes / 1048576).toLocaleString("ru-RU", { maximumFractionDigits: 1 }) +
  " МиБ";
const labels = {
  check: "Проверить GitHub",
  update: "Установить обновление",
  packages: "Обновить список пакетов",
  cache: "Очистить кэш APT",
  images: "Удалить образы без тегов",
  reboot: "Перезагрузить Ubuntu",
};
type Action = keyof typeof labels;
type Ticket = {
  code: string;
  action: Action;
  target: string | number | string[] | null;
};
const results: Record<string, string> = {
  checked: "Проверка GitHub завершена.",
  unconfirmed:
    "Агент не подтвердил получение запроса. Проверьте состояние сервера перед повтором.",
  done: "Агент выполнил действие.",
  updated: "Новая версия прошла проверку работоспособности.",
  failed:
    "Не удалось выполнить действие. Проверьте состояние сервера и доступ к GitHub.",
  changed: "Данные изменились. Обновите сведения и повторите подтверждение.",
  rollback: "Обновление не прошло проверку. Прежняя версия снова запущена.",
  backup_failed:
    "Не удалось скопировать данные. Прежняя версия снова запущена.",
};

export function Diagnosis({
  state,
  offline,
}: {
  state: State;
  offline: boolean;
}) {
  const [busy, wait] = useState(false),
    [answer, show] = useState(""),
    [question, ask] = useState("");
  const enabled =
    state.config.admin_enabled && state.config.admin_ai && state.hasKey;
  async function diagnose() {
    wait(true);
    show("");
    try {
      show(
        (
          await api<{ text: string }>("admin/diagnose", {
            question: question.trim(),
          })
        ).text,
      );
    } catch (e) {
      show((e as Error).message);
    } finally {
      wait(false);
    }
  }
  return (
    <details className="tile diagnosis">
      <summary>
        <Sparkles /> Диагностика с ИИ
      </summary>
      {enabled ? (
        <>
          <small>
            По запросу отправим модели сводку за последние 15 минут по выбранным
            источникам. Для Docker включим имена контейнеров и счётчики ошибок.
            Действуют лимиты нейросети.
          </small>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (!busy && !offline) diagnose();
            }}
          >
            <input
              aria-label="Вопрос для диагностики"
              value={question}
              disabled={busy}
              onChange={(e) => ask(e.target.value)}
              placeholder="Что проверить? Можно оставить пустым"
              maxLength={600}
            />
            <button className="primary" disabled={busy || offline}>
              {busy ? <LoaderCircle className="spin" /> : <Activity />}
              Проанализировать
            </button>
          </form>
          {answer && (
            <div className="diagnosis-answer" role="status">
              {answer}
            </div>
          )}
        </>
      ) : (
        <p>
          Для диагностики подключите <a href="#ai">нейросеть</a> и включите
          разбор вопросов в разделе <a href="#admin">«Администратор»</a>.
        </p>
      )}
    </details>
  );
}

export function HostPage({
  updates,
  state,
  offline,
  notify,
  refresh,
}: {
  updates: boolean;
  state: State;
  offline: boolean;
  notify: Notify;
  refresh: () => Promise<void>;
}) {
  const host = state.host;
  const [busy, wait] = useState(false),
    [ticket, prompt] = useState<Ticket>();
  const [queued, queue] = useState(false);
  async function send(t: Ticket) {
    await api("host/confirm", { code: t.code });
    prompt(undefined);
    notify("Запрос передан агенту. Дождитесь результата.");
    queue(true);
    window.setTimeout(() => {
      queue(false);
      refresh();
    }, 2200);
  }
  async function action(key: Action, confirmed?: Ticket) {
    wait(true);
    try {
      const t =
        confirmed ?? (await api<Ticket>("host/prepare", { action: key }));
      if (confirmed || key === "check") await send(t);
      else prompt(t);
    } catch (e) {
      prompt(undefined);
      notify((e as Error).message, true);
    } finally {
      wait(false);
    }
  }
  const blocked = busy || offline || host?.busy || queued;
  function button(key: Action, disabled = false) {
    return (
      <button
        className={key === "update" ? "primary" : "soft"}
        disabled={
          blocked ||
          disabled ||
          !!ticket ||
          (key !== "check" && (!state.recentCode || host?.preview))
        }
        onClick={() => action(key)}
      >
        {key === "check" && <RefreshCw />}
        {labels[key]}
      </button>
    );
  }
  if (host === undefined) return <p>Проверяем связь с агентом…</p>;
  if (!host || (!updates && host.preview))
    return (
      <section className="tile">
        <h2>
          <Wrench />
          {state.preview && !updates
            ? "Локальная проверка"
            : "Агент недоступен"}
        </h2>
        <p>
          {state.preview && !updates
            ? "Обслуживание Ubuntu доступно после подключения агента на сервере. Управление Windows и виртуальной машиной Docker отключено."
            : "Для связи с сервером нужен агент из комплекта проекта. Проверьте инструкцию в README и состояние службы secretary-host."}
        </p>
        <p>
          <a href="#monitor">Перейти к мониторингу и диагностике →</a>
        </p>
      </section>
    );
  const [used, total] = host.disk;
  return (
    <div className="operations">
      {host.preview ? (
        <small>
          Локальная копия · проверка относительно последнего коммита проекта.
          Установка отключена.
        </small>
      ) : (
        !state.recentCode && (
          <div className="warning">
            <ShieldCheck /> Для изменений выйдите из панели и войдите по
            одноразовому коду из /login или терминала. Подтверждение доступно 5
            минут после входа.
          </div>
        )
      )}
      {(host.busy || queued || results[host.result]) && (
        <div role="status" className="op-status">
          {host.busy || queued ? (
            <>
              <LoaderCircle className="spin" />
              {queued || host.stage === "pending"
                ? "Ожидание ответа агента"
                : labels[host.stage as Action] || "Проверка состояния"}
              …
            </>
          ) : (
            results[host.result]
          )}
        </div>
      )}
      {updates ? (
        <>
          <section className="tile">
            <div className="tilehead">
              <h2>
                <GitBranch /> {host.repository || "GitHub"} · main
              </h2>
              {button("check")}
            </div>
            <div className="op-versions">
              <div>
                <small>
                  {host.preview ? "Локальный коммит" : "Установлено"}
                </small>
                <strong>{host.revision.slice(0, 10) || "—"}</strong>
              </div>
              <div>
                <small>На GitHub</small>
                <strong>{host.latest.slice(0, 10) || "—"}</strong>
              </div>
              <div>
                <small>Новых коммитов</small>
                <strong>{host.count ?? "—"}</strong>
              </div>
            </div>
            <small>
              Последняя успешная проверка · {when(host.checked)}. Автоматически
              каждые 30 минут.
            </small>
            {host.gitError ? (
              <p className="warning">
                Не удалось проверить ветку main. Проверьте доступ сервера к
                репозиторию и историю коммитов.
              </p>
            ) : host.count === 0 ? (
              <p className="green">Новых коммитов нет.</p>
            ) : null}
            {host.commits.map((item, i) => (
              <p key={i} className="op-commit">
                {item}
              </p>
            ))}
          </section>
          <section className="tile">
            <h2>
              <ShieldCheck /> Установка с проверкой
            </h2>
            <p>
              Агент соберёт образ, ненадолго остановит бота и запустит новую
              версию на копии данных. При ошибке запуска он вернёт прежнюю
              версию и её том.
            </p>
            {host.backup && (
              <small>
                Сохранена предыдущая версия · {host.backup.slice(0, 10)}
              </small>
            )}
            <div className="op-actions">
              {button("update", !host.count || host.gitError)}
            </div>
          </section>
        </>
      ) : (
        <>
          <section className="tile">
            <div className="tilehead">
              <h2>
                <Wrench />
                Ubuntu
              </h2>
              {button("packages")}
            </div>
            <div className="op-versions">
              <div>
                <small>Доступно обновлений</small>
                <strong>{host.packages ?? "—"}</strong>
              </div>
              <div>
                <small>Нужна перезагрузка</small>
                <strong>
                  {host.reboot === null ? "—" : host.reboot ? "Да" : "Нет"}
                </strong>
              </div>
              <div>
                <small>Корневой раздел</small>
                <strong>
                  {total ? Math.round((100 * used) / total) + "%" : "—"}
                </strong>
              </div>
            </div>
            <small>
              Список пакетов от {when(host.packageTime)}. Проверка не
              устанавливает обновления.
            </small>
            <div className="op-actions">{button("reboot")}</div>
          </section>
          <section className="tile">
            <h2>
              <HardDrive /> Место на диске
            </h2>
            <p>
              {total ? size(used) + " из " + size(total) : "Нет данных о диске"}
            </p>
            <div className="op-row">
              <span>
                Кэш пакетов · {host.cache === null ? "—" : size(host.cache)}
              </span>
              {button("cache", !host.cache)}
            </div>
            <div className="op-row">
              <span>
                Образы без тегов · {host.imageTime ? host.images.length : "—"}
              </span>
              {button("images", !host.images.length)}
            </div>
            <small>
              До 50 образов за раз. Тома с данными остаются на месте.
            </small>
          </section>
          <section className="tile">
            <h2>
              <Activity /> Процессы
            </h2>
            <small>
              По средней загрузке CPU с момента запуска. Аргументы команд
              скрыты.
            </small>
            {host.processes.map((p, i) => (
              <div className="op-process" key={i}>
                <span>{p.name}</span>
                <span>{p.cpu}% CPU</span>
                <span>{size(p.ram)}</span>
              </div>
            ))}
          </section>
        </>
      )}
      {ticket && (
        <div className="op-shade">
          <section
            className="tile op-confirm"
            role="dialog"
            aria-modal="true"
            aria-label="Подтвердите действие"
          >
            <h2>{labels[ticket.action]}?</h2>
            <p>
              {ticket.action === "update"
                ? "Коммит " +
                  ticket.target +
                  ". Бот и панель будут временно недоступны."
                : ticket.action === "reboot"
                  ? "Все сервисы сервера временно остановятся. Сохраните работу перед перезагрузкой."
                  : ticket.action === "cache"
                    ? "Будут удалены скачанные пакеты APT. Объём кэша · " +
                      size(Number(ticket.target))
                    : ticket.action === "images"
                      ? "Будут удалены перечисленные образы без тегов."
                      : "Будут загружены свежие списки пакетов Ubuntu."}
            </p>
            {Array.isArray(ticket.target) && (
              <pre>{ticket.target.join("\n")}</pre>
            )}
            <small>Подтверждение действует 60 секунд.</small>
            <div className="op-actions">
              <button
                className="soft"
                autoFocus
                disabled={busy}
                onClick={() => prompt(undefined)}
              >
                Отмена
              </button>
              <button
                className="primary"
                disabled={blocked || !state.recentCode}
                onClick={() => action(ticket.action, ticket)}
              >
                Подтвердить
              </button>
            </div>
          </section>
        </div>
      )}
    </div>
  );
}

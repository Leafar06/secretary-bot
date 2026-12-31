import { useEffect, useRef, useState } from "react";
import {
  LoaderCircle,
  Play,
  RotateCw,
  ShieldCheck,
  Square,
} from "lucide-react";
import { api, Container, Notify } from "./api";

type Access = NonNullable<Container["access"]>;
const labels = {
  view: "Только просмотр",
  panel: "Панель",
  both: "Панель и Telegram",
};
const verbs = {
  start: "Запустить",
  stop: "Остановить",
  restart: "Перезапустить",
};
type Action = keyof typeof verbs;
type Change = { row: Container } & (
  { access: Access } | { action: Action; code: string }
);

function Confirmation({
  change,
  close,
  apply,
}: {
  change: Change;
  close: () => void;
  apply: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const access = "access" in change;
  const interrupt = !access && change.action !== "start";
  useEffect(() => {
    const el = dialog.current!;
    el.showModal();
    return () => el.close();
  }, []);
  return (
    <dialog
      ref={dialog}
      className="presets command-confirm"
      onCancel={close}
      aria-labelledby="confirm-title"
    >
      <h2 id="confirm-title">
        <ShieldCheck />
        {access ? "Изменить доступ" : verbs[change.action] + " контейнер?"}
      </h2>
      <p>
        <strong>{change.row.name}</strong> · {change.row.id}
      </p>
      {access ? (
        <p>
          Новый доступ — <strong>{labels[change.access]}</strong>.{" "}
          {change.access === "view"
            ? "Управление из панели и Telegram будет отключено."
            : change.access === "both"
              ? "Панель и привязанный владелец в личном чате смогут запускать, останавливать и перезапускать этот контейнер."
              : "Управление будет доступно только в панели."}
        </p>
      ) : (
        <p>
          {interrupt
            ? "Сервис станет недоступен, текущие запросы могут прерваться. "
            : "Docker запустит приложение с его текущими настройками. "}
          Подтверждение действует 60 секунд.
        </p>
      )}
      <div className="actions">
        <button autoFocus className="soft" onClick={close}>
          Отмена
        </button>
        <button
          className={interrupt ? "primary danger-action" : "primary"}
          onClick={apply}
        >
          {access ? "Применить" : verbs[change.action]}
        </button>
      </div>
    </dialog>
  );
}

export function useDockerActions(notify: Notify, refresh: () => Promise<void>) {
  const [pending, ask] = useState<Change>();
  const [busy, wait] = useState("");
  async function run(row: Container, job: () => Promise<void>) {
    wait(row.id);
    try {
      await job();
    } catch (e) {
      notify((e as Error).message, true);
    } finally {
      await refresh();
      wait("");
    }
  }
  async function prepare(row: Container, action: Action) {
    wait(row.id);
    try {
      const reply = await api<{ code: string; name: string; id: string }>(
        "docker/prepare",
        { id: row.target, action },
      );
      if (reply.id !== row.id || reply.name !== row.name)
        throw Error("Контейнер изменился. Обновите данные.");
      ask({ row, action, code: reply.code });
    } catch (e) {
      notify((e as Error).message, true);
    } finally {
      wait("");
    }
  }
  function cancel(change: Change) {
    ask(undefined);
    if ("code" in change)
      void api("docker/cancel", { code: change.code }).catch((e) =>
        notify((e as Error).message, true),
      );
  }
  function apply(change: Change) {
    ask(undefined);
    run(change.row, async () => {
      if ("access" in change) {
        await api("docker/access", {
          id: change.row.target,
          access: change.access,
        });
        notify("Доступ изменён · " + labels[change.access]);
      } else {
        const result = await api<{ message: string }>("docker/confirm", {
          code: change.code,
        });
        notify(result.message);
      }
    });
  }
  return {
    busy,
    prepare,
    ask,
    dialog: pending && (
      <Confirmation
        change={pending}
        close={() => cancel(pending)}
        apply={() => apply(pending)}
      />
    ),
  };
}

export function DockerControls({
  row,
  actions,
  available,
  telegramReady,
}: {
  row: Container;
  actions: ReturnType<typeof useDockerActions>;
  available: boolean;
  telegramReady: boolean;
}) {
  const active = row.state === "running";
  const canStart = ["exited", "created"].includes(row.state);
  if (actions.busy === row.id)
    return (
      <div className="control-note">
        <LoaderCircle className="spin" />
        Выполняется запрос…
      </div>
    );
  if (!available)
    return <div className="control-note">Управление временно недоступно.</div>;
  if (!row.target)
    return (
      <div className="control-note">
        <ShieldCheck />
        Контейнер защищён или недоступен для управления.
      </div>
    );
  return (
    <div className="docker-controls">
      <fieldset disabled={!!actions.busy}>
        <label>
          <ShieldCheck /> Доступ
          <select
            aria-label={"Доступ к " + row.name}
            value={row.access}
            onChange={(e) =>
              actions.ask({ row, access: e.target.value as Access })
            }
          >
            {Object.entries(labels).map(([id, text]) => (
              <option key={id} value={id}>
                {text}
              </option>
            ))}
          </select>
        </label>
        {row.access !== "view" && (
          <div className="docker-buttons">
            {canStart ? (
              <button
                className="soft control"
                onClick={() => actions.prepare(row, "start")}
              >
                <Play />
                Запустить
              </button>
            ) : active ? (
              <>
                <button
                  className="soft control"
                  onClick={() => actions.prepare(row, "restart")}
                >
                  <RotateCw />
                  Перезапустить
                </button>
                <button
                  className="soft control stop-control"
                  onClick={() => actions.prepare(row, "stop")}
                >
                  <Square />
                  Остановить
                </button>
              </>
            ) : (
              <small>Для этого состояния действий нет.</small>
            )}
          </div>
        )}
      </fieldset>
      {row.access === "both" && (
        <small>
          {telegramReady ? (
            <>
              Управление в личке · <code>/docker_manage</code>
            </>
          ) : (
            <>
              Для команд в Telegram{" "}
              <a href="#admin">подключите администратора</a> с доступом к
              Docker.
            </>
          )}
        </small>
      )}
    </div>
  );
}

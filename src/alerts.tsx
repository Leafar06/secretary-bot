import { FormEvent, useState } from "react";
import {
  Bell,
  Boxes,
  Clock3,
  Server,
  Send,
  Save,
  CircleAlert,
  LoaderCircle,
  ShieldCheck,
  Cpu,
  MemoryStick,
  HardDrive,
} from "lucide-react";
import { api, AlertRules, Notify, State } from "./api";
import { Toggle } from "./administrator";
import "./alerts.css";

const thresholds = [
  ["cpu", "Процессор", Cpu],
  ["memory", "Оперативная память", MemoryStick],
  ["disk", "Диск данных", HardDrive],
] as const;
const containerRules = [
  [
    "stopped",
    "Остановка или перезапуск",
    "Также при паузе и исчезновении контейнера.",
  ],
  [
    "unhealthy",
    "Ошибка проверки состояния",
    "Docker пометил контейнер как unhealthy.",
  ],
  ["missing", "Нет данных Docker", "Сборщик перестал обновлять показатели."],
  [
    "restarts",
    "Частые перезапуски",
    "От трёх автоматических перезапусков за 10 минут.",
  ],
] as const;
const extraRules = [
  [
    "api",
    "Ошибка API нейросети",
    "По последнему запросу бота. Следующий успешный ответ снимает предупреждение.",
  ],
  ["updates", "Обновление на GitHub", "Новый коммит в ветке main."],
  [
    "backup",
    "Сбой резервного копирования",
    "Копирование данных перед обновлением не удалось.",
  ],
] as const;

function same(a: AlertRules, b: AlertRules) {
  return (Object.keys(a) as (keyof AlertRules)[]).every((k) => a[k] === b[k]);
}

type Props = {
  state: State;
  refresh: () => Promise<void>;
  notify: Notify;
  offline: boolean;
};

export function Alerts({ state, refresh, notify, offline }: Props) {
  const cfg = state.config,
    current = cfg.alerts,
    status = state.alertStatus;
  const [base, baseline] = useState(current);
  const [rules, set] = useState(current);
  const [busy, wait] = useState("");
  const dirty = !same(rules, base);
  const conflict = !same(base, current) && !busy;
  const telegram = state.hasToken && !state.pairing && state.status === "on";
  const ready = telegram && cfg.admin_enabled && !offline;
  const server = cfg.admin_sources !== "docker",
    docker = cfg.admin_sources !== "server";
  const valid =
    (server &&
      (rules.reboot || thresholds.some(([key]) => rules[key] !== null))) ||
    (docker && containerRules.some(([key]) => rules[key])) ||
    extraRules.some(([key]) => rules[key]) ||
    rules.balance_cny !== null ||
    rules.balance_usd !== null;
  const update = (change: Partial<AlertRules>) => set({ ...rules, ...change });
  function reset() {
    baseline(current);
    set(current);
  }
  async function action(test: boolean) {
    wait(test ? "test" : "save");
    try {
      if (test) {
        await api("alerts/test", {});
        notify("Проверочное сообщение отправлено в Telegram");
      } else {
        await api("settings/alerts", { alerts: rules, previousAlerts: base });
        baseline(rules);
        notify("Правила уведомлений сохранены");
      }
    } catch (e) {
      notify((e as Error).message, true);
    } finally {
      await refresh();
      wait("");
    }
  }
  const watching = current.enabled && ready;
  return (
    <form
      className="alert-page"
      onSubmit={(e: FormEvent) => {
        e.preventDefault();
        if (!conflict && dirty && !busy) action(false);
      }}
    >
      <fieldset disabled={!!busy}>
        <section className="tile delivery">
          <div className="delivery-top">
            <div className="alert-icon">
              <Bell />
            </div>
            <Toggle
              title="Уведомления в Telegram"
              hint={
                "Только владельцу" +
                (cfg.owner_username ? " @" + cfg.owner_username : "") +
                " в личные сообщения"
              }
              checked={rules.enabled}
              change={(enabled) => update({ enabled })}
            />
            <button
              type="button"
              className="soft"
              disabled={!ready}
              onClick={() => action(true)}
            >
              {busy === "test" ? <LoaderCircle className="spin" /> : <Send />}
              Отправить тест
            </button>
          </div>
          <div className="delivery-status">
            <span className={watching && !status?.error ? "green" : ""}>
              <i />
              {!current.enabled
                ? "Выключены"
                : !ready
                  ? "Ожидание подключения"
                  : status?.error
                    ? "Ошибка"
                    : status?.checked
                      ? "Проверки активны"
                      : "Ожидание проверки"}
            </span>
            {!telegram && (
              <a href="#telegram">
                {state.hasToken ? "Проверить Telegram" : "Подключить Telegram"}
              </a>
            )}
            {!cfg.admin_enabled && <a href="#admin">Включить администратора</a>}
            {watching && status?.checked && (
              <span>
                Проверено в{" "}
                {new Date(status.checked * 1000).toLocaleTimeString("ru-RU")}
              </span>
            )}
            {watching && !!status?.pending && (
              <span>Ожидают подтверждения · {status.pending}</span>
            )}
            <a className="alert-log" href="#events">
              Журнал событий
            </a>
          </div>
        </section>
        {status?.error && (
          <div className="warning" role="alert">
            {status.error}
          </div>
        )}
        {watching && !!status?.active.length && (
          <section className="tile incidents">
            <h2>
              <CircleAlert />
              Открытые предупреждения · {status.active.length}
            </h2>
            {status.active.map((line, i) => (
              <p key={i}>{line}</p>
            ))}
            <small>Значения на момент отправки.</small>
          </section>
        )}
        <div className="alert-grid">
          <section className="tile">
            <h2>
              <Server />
              Сервер
            </h2>
            <small>
              {server ? (
                "При достижении порога или его превышении."
              ) : (
                <a href="#admin">
                  Разрешить данные сервера в настройках администратора
                </a>
              )}
            </small>
            <fieldset disabled={!server}>
              {thresholds.map(([key, title, Icon]) => (
                <div className="alert-threshold" key={key}>
                  <Icon />
                  <span>{title}</span>
                  {rules[key] !== null ? (
                    <label className="threshold-input">
                      <input
                        aria-label={"Порог · " + title}
                        type="number"
                        required
                        min={1}
                        max={100}
                        value={rules[key] || ""}
                        onChange={(e) =>
                          update({ [key]: Number(e.target.value) })
                        }
                      />
                      <span>%</span>
                    </label>
                  ) : (
                    <small>Выкл.</small>
                  )}
                  <label className="admin-toggle">
                    <input
                      type="checkbox"
                      role="switch"
                      aria-label={title}
                      checked={rules[key] !== null}
                      onChange={(e) =>
                        update({
                          [key]: e.target.checked ? (base[key] ?? 90) : null,
                        })
                      }
                    />
                  </label>
                </div>
              ))}
              <Toggle
                title="Нужна перезагрузка"
                hint="Ubuntu установила флаг перезагрузки. Требуется агент."
                checked={rules.reboot}
                change={(reboot) => update({ reboot })}
              />
            </fieldset>
          </section>
          <section className="tile">
            <h2>
              <Boxes />
              Docker
            </h2>
            <small>
              {docker ? (
                "Уже остановленные контейнеры пропускаются."
              ) : (
                <a href="#admin">
                  Разрешить Docker в настройках администратора
                </a>
              )}
            </small>
            <fieldset disabled={!docker}>
              {containerRules.map(([key, title, hint]) => (
                <Toggle
                  key={key}
                  title={title}
                  hint={hint}
                  checked={rules[key]}
                  change={(checked) => update({ [key]: checked })}
                />
              ))}
            </fieldset>
            {watching && status?.dockerError && (
              <small className="red">
                {status.dockerError === "disabled"
                  ? "Сбор Docker отключён для этого запуска."
                  : "Нет свежего снимка Docker. Проверьте сборщик."}
              </small>
            )}
          </section>
          <section className="tile">
            <h2>
              <Bell />
              Платформа
            </h2>
            <small>
              Для проверки обновлений и копирования нужен агент сервера.
            </small>
            <fieldset>
              {extraRules.map(([key, title, hint]) => (
                <Toggle
                  key={key}
                  title={title}
                  hint={hint}
                  checked={rules[key]}
                  change={(value) => update({ [key]: value })}
                />
              ))}
            </fieldset>
          </section>
          <section className="tile">
            <h2>
              <CircleAlert />
              Низкий баланс DeepSeek
            </h2>
            <small>
              При остатке на уровне порога или ниже. Используется только валюта
              из ответа DeepSeek.
            </small>
            <fieldset>
              {(["balance_cny", "balance_usd"] as const).map((key, i) => (
                <div key={key} className="alert-threshold">
                  <span>{i ? "Доллары · USD" : "Юани · CNY"}</span>
                  {rules[key] !== null ? (
                    <label className="threshold-input currency-limit">
                      <input
                        aria-label={i ? "Порог USD" : "Порог CNY"}
                        type="number"
                        step="0.01"
                        min="0.01"
                        max="100000"
                        required
                        value={rules[key] || ""}
                        onChange={(e) =>
                          update({ [key]: Number(e.target.value) })
                        }
                      />
                    </label>
                  ) : (
                    <small>Выкл.</small>
                  )}
                  <label className="admin-toggle">
                    <input
                      type="checkbox"
                      role="switch"
                      aria-label={i ? "Баланс USD" : "Баланс CNY"}
                      checked={rules[key] !== null}
                      onChange={(e) =>
                        update({
                          [key]: e.target.checked
                            ? (base[key] ?? (i ? 1 : 2))
                            : null,
                        })
                      }
                    />
                  </label>
                </div>
              ))}
              <small>
                {cfg.provider === "deepseek" && state.hasKey
                  ? "Остаток проверяется каждые 15 минут."
                  : "Подключите DeepSeek в разделе «Нейросеть»."}
              </small>
            </fieldset>
          </section>
        </div>
        <section className="tile alert-timing">
          <label>
            <Clock3 />
            Длительность сбоя
            <select
              value={rules.delay}
              onChange={(e) => update({ delay: Number(e.target.value) })}
            >
              <option value={10}>10 секунд</option>
              <option value={30}>30 секунд</option>
              <option value={60}>1 минута</option>
              <option value={180}>3 минуты</option>
              <option value={300}>5 минут</option>
            </select>
          </label>
          <Toggle
            title="Сообщать о восстановлении"
            hint="После такого же периода стабильной работы."
            checked={rules.recovery}
            change={(recovery) => update({ recovery })}
          />
        </section>
        {conflict && (
          <div role="alert" className="warning">
            Правила изменились в другой вкладке.{" "}
            <button type="button" onClick={reset}>
              Загрузить сохранённые
            </button>
          </div>
        )}
        {rules.enabled && !valid && (
          <div role="alert" className="warning">
            Выберите хотя бы одно доступное правило.
          </div>
        )}
        <div className="alert-footer">
          <small>
            <ShieldCheck />
            Одна тревога на сбой. Без запросов к нейросети.
          </small>
          {dirty && !conflict && (
            <button type="button" onClick={reset}>
              Отменить
            </button>
          )}
          <button
            className="primary"
            disabled={
              offline || conflict || !dirty || (rules.enabled && !valid)
            }
          >
            {busy === "save" ? <LoaderCircle className="spin" /> : <Save />}
            Сохранить
          </button>
        </div>
      </fieldset>
    </form>
  );
}

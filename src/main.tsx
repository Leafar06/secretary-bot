import { useState, useEffect, useRef, FormEvent } from "react";
import { createRoot } from "react-dom/client";
import {
  Send,
  LayoutDashboard,
  Activity,
  Boxes,
  Bell,
  ScrollText,
  RefreshCw,
  Menu,
  X,
  BrainCircuit,
  SlidersHorizontal,
  Play,
  Square,
  CheckCircle,
  AlertCircle,
  LoaderCircle,
  LogOut,
  ArrowRight,
  ShieldCheck,
  Bot,
  KeyRound,
  Wallet,
  Wrench,
  GitPullRequest,
} from "lucide-react";
import "@fontsource-variable/onest";
import "./style.css";
import "./dashboard.css";
import { Dashboard, Journal } from "./dashboard";
import { SystemMonitor, DockerMonitor } from "./monitor";
import "./monitor.css";
import { api, State, LoginRequired } from "./api";
import { Panels } from "./panels";
import { Alerts } from "./alerts";
import { Finance } from "./finance";
import { HostPage, Diagnosis } from "./operations";

const tabs = {
  overview: ["Обзор", LayoutDashboard],
  finance: ["Расходы", Wallet],
  maintenance: ["Обслуживание", Wrench],
  updates: ["Обновления", GitPullRequest],
  monitor: ["Мониторинг", Activity],
  docker: ["Docker", Boxes],
  admin: ["Администратор", Bot],
  alerts: ["Уведомления", Bell],
  events: ["Журнал событий", ScrollText],
  telegram: ["Telegram", Send],
  ai: ["Нейросеть", BrainCircuit],
  persona: ["Поведение", SlidersHorizontal],
  access: ["Доступ", ShieldCheck],
} as const;
const groups = [
  ["Платформа", ["overview", "finance", "events"]],
  ["Сервер", ["monitor", "docker", "maintenance", "admin", "alerts"]],
  ["Telegram-бот", ["telegram", "ai", "persona"]],
  ["Система", ["updates", "access"]],
] as const;
export type Tab = keyof typeof tabs;
const current = (): Tab =>
  Object.hasOwn(tabs, location.hash.slice(1))
    ? (location.hash.slice(1) as Tab)
    : "overview";
function Login({ onLogin }: { onLogin: () => Promise<void> }) {
  const [byCode, mode] = useState(
    localStorage.getItem("signInMethod") !== "password",
  );
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [code, enter] = useState("");
  const [showWarning, setShowWarning] = useState(false);
  const [message, warn] = useState("");
  const [busy, wait] = useState(false);
  async function submit(e: FormEvent) {
    e.preventDefault();
    wait(true);
    warn("");
    try {
      const result = await api<{ warnPassword: boolean }>(
        byCode ? "login" : "password-login",
        byCode ? { code } : { username, password },
      );
      localStorage.setItem("signInMethod", byCode ? "code" : "password");
      setPassword("");
      enter("");
      if (result.warnPassword) setShowWarning(true);
      else await onLogin();
    } catch (e) {
      warn((e as Error).message);
      enter("");
    } finally {
      wait(false);
    }
  }
  return (
    <main className="entrance">
      <div className="login">
        <div className="hero">
          <div className="art">
            <img src="/assistant.png" alt="" />
          </div>
          <div className="brand">
            <img src="/logo.svg" width="31" alt="" />
            Секретарь
          </div>
        </div>
        {showWarning ? (
          <section
            className="password-notice"
            role="alert"
            aria-labelledby="password-title"
          >
            <h1 id="password-title">Смените стандартный пароль</h1>
            <p>
              Если панель доступна в интернете, любой, кто знает стандартный
              пароль, может войти и управлять ботом. Задайте свой пароль в
              разделе «Доступ».
            </p>
            <button
              className="primary"
              autoFocus
              onClick={() => {
                location.hash = "access";
                onLogin();
              }}
            >
              <KeyRound /> Сменить пароль
            </button>
            <button className="soft" onClick={onLogin}>
              Напомнить при следующем входе
            </button>
          </section>
        ) : (
          <form onSubmit={submit}>
            <h1>Вход в панель</h1>
            <div className="modes">
              <button
                type="button"
                aria-pressed={byCode}
                disabled={busy}
                onClick={() => {
                  mode(true);
                  warn("");
                  setPassword("");
                }}
              >
                <Send />
                По коду
              </button>
              <button
                type="button"
                aria-pressed={!byCode}
                disabled={busy}
                onClick={() => {
                  mode(false);
                  warn("");
                  enter("");
                }}
              >
                <KeyRound />
                По паролю
              </button>
            </div>
            {byCode ? (
              <>
                <p>
                  Получите код в личном чате своего бота по команде{" "}
                  <code>/login</code>. Для первого входа на сервере выполните в
                  папке проекта{" "}
                  <code>docker compose exec -T secretary python auth.py</code>.
                  Код действует 5 минут.
                </p>
                <label htmlFor="code">Одноразовый код</label>
                <input
                  id="code"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  placeholder="00000000"
                  pattern="[0-9]{8}"
                  required
                  value={code}
                  onChange={(e) =>
                    enter(e.target.value.replace(/[^0-9]/g, "").slice(0, 8))
                  }
                />
              </>
            ) : (
              <>
                <label>
                  Логин
                  <input
                    name="username"
                    autoComplete="username"
                    required
                    maxLength={64}
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                  />
                </label>
                <label>
                  Пароль
                  <input
                    type="password"
                    name="password"
                    autoComplete="current-password"
                    placeholder="Ваш пароль"
                    required
                    maxLength={256}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                  />
                </label>
              </>
            )}
            {message && (
              <p role="alert" className="warning">
                {message}
              </p>
            )}
            <button
              className="primary"
              disabled={
                (byCode ? code.length !== 8 : !username || !password) || busy
              }
            >
              Войти {busy ? <LoaderCircle className="spin" /> : <ArrowRight />}
            </button>
          </form>
        )}
      </div>
    </main>
  );
}
function Access({
  state,
  refresh,
  notify,
}: {
  state: State;
  refresh: () => Promise<void>;
  notify: (text: string, error?: boolean) => void;
}) {
  const [busy, wait] = useState(false);
  const needsCurrent = state.hasPassword && !state.recentCode;
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const values = new FormData(form);
    const password = String(values.get("password"));
    if (password !== values.get("repeat")) {
      notify("Пароли не совпадают.", true);
      return;
    }
    if (Array.from(password).length < 4) {
      notify("Введите не менее 4 символов.", true);
      return;
    }
    wait(true);
    try {
      await api("password", { password, current: values.get("current") || "" });
      form.reset();
      localStorage.setItem("signInMethod", "password");
      notify("Пароль сохранён. Остальные сеансы завершены.");
    } catch (e) {
      notify((e as Error).message, true);
    } finally {
      await refresh();
      wait(false);
    }
  }
  return (
    <form className="card" onSubmit={submit}>
      <h2>
        <ShieldCheck />
        {state.hasPassword ? "Сменить пароль" : "Задать пароль"}
      </h2>
      <p>
        {state.initialPassword && "Сейчас действует стандартный пароль. "}
        Вход по коду останется доступен. После сохранения пароля остальные
        устройства выйдут из панели.
      </p>
      <label>
        Логин
        <input value="admin" readOnly name="username" autoComplete="username" />
      </label>
      {!state.hasPassword && !state.recentCode ? (
        <p className="warning">
          Для установки пароля войдите заново с помощью /login. Установить
          пароль можно в течение 5 минут после входа по коду.
        </p>
      ) : (
        <>
          {needsCurrent && (
            <label>
              Текущий пароль
              <input
                name="current"
                type="password"
                autoComplete="current-password"
                required
                maxLength={256}
              />
            </label>
          )}
          <label>
            Новый пароль
            <input
              name="password"
              type="password"
              autoComplete="new-password"
              required
              minLength={4}
              maxLength={256}
            />
          </label>
          <small>
            От 4 до 256 символов. Для доступа через интернет выберите длинную
            уникальную фразу.
          </small>
          <label>
            Повторите новый пароль
            <input
              name="repeat"
              type="password"
              autoComplete="new-password"
              required
              minLength={4}
              maxLength={256}
            />
          </label>
          <div className="actions">
            <button disabled={busy} className="primary">
              <KeyRound />
              Сохранить пароль
            </button>
          </div>
        </>
      )}
      <p>
        Если забыли пароль, выйдите и войдите по одноразовому коду. Команда
        /logout в личке завершит все сеансы.
      </p>
    </form>
  );
}
function App() {
  const drawer = useRef<HTMLDialogElement>(null);
  const [updated, updateTime] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const financeDays = useRef(7);
  const [tab, select] = useState(current);
  const [state, set] = useState<State>();
  const [locked, lock] = useState(false);
  const [offline, fail] = useState(false);
  const [busy, toggle] = useState(false);
  const [notice, show] = useState({ text: "", error: false });
  const timer = useRef(0),
    serial = useRef(0);
  function notify(text: string, error = false) {
    clearTimeout(timer.current);
    show({ text, error });
    timer.current = window.setTimeout(
      () => show({ text: "", error: false }),
      5200,
    );
  }
  async function refresh() {
    const seq = ++serial.current;
    try {
      const page = current();
      const next = await api<State>(
        "state" +
          (page === "finance"
            ? "?view=finance&days=" + financeDays.current
            : [
                  "overview",
                  "events",
                  "monitor",
                  "docker",
                  "alerts",
                  "maintenance",
                  "updates",
                ].includes(page)
              ? "?view=" + page
              : ""),
      );
      if (seq === serial.current) {
        set(next);
        updateTime(new Date().toLocaleTimeString("ru-RU"));
        lock(false);
        fail(false);
      }
    } catch (e) {
      if (seq !== serial.current) return;
      if (e instanceof LoginRequired) {
        set(undefined);
        lock(true);
        fail(false);
        show({ text: "", error: false });
      } else fail(true);
    }
  }
  useEffect(() => {
    const change = () => {
      select(current());
      drawer.current?.close();
      window.scrollTo(0, 0);
    };
    window.addEventListener("hashchange", change);
    if (!locked) refresh();
    const t = setInterval(
      () => {
        if (!locked && !document.hidden) refresh();
      },
      ["monitor", "docker", "overview"].includes(tab) ? 2000 : 5000,
    );
    const focus = () => {
      if (!locked) refresh();
    };
    window.addEventListener("focus", focus);
    return () => {
      clearInterval(t);
      window.removeEventListener("focus", focus);
      window.removeEventListener("hashchange", change);
    };
  }, [locked, tab]);
  async function logout() {
    try {
      await api("logout", {});
    } catch (e) {
      if (!(e instanceof LoginRequired)) {
        notify("Не удалось завершить сеанс. Проверьте связь с сервером.", true);
        return;
      }
    }
    serial.current++;
    set(undefined);
    lock(true);
  }
  if (locked)
    return (
      <Login
        onLogin={async () => {
          select(current());
          await refresh();
        }}
      />
    );
  if (!state)
    return (
      <main>
        <p>
          {offline
            ? "Нет связи с сервером. Проверьте, что контейнер панели запущен."
            : "Загрузка…"}
        </p>
      </main>
    );
  const running = state?.status !== "off";
  async function start() {
    toggle(true);
    try {
      await api("telegram/" + (running ? "stop" : "start"), {});
      await refresh();
    } catch (e) {
      notify((e as Error).message, true);
    } finally {
      toggle(false);
    }
  }
  const online = state?.status === "on" && !state.pairing && !offline;
  const pageTitle = tab === "overview" ? "Обзор системы" : tabs[tab][0];
  const hasDeepSeek = state.config.provider === "deepseek" && state.hasKey;
  const status = offline
    ? "Нет связи"
    : state.pairing
      ? "Привязка"
      : online
        ? "Запущен"
        : state.status === "retry"
          ? "Переподключение"
          : state.hasToken
            ? "Остановлен"
            : "Не подключён";
  const control = state.hasToken && !state.pairing && (
    <button className="soft control" disabled={busy || offline} onClick={start}>
      {busy ? (
        <LoaderCircle className="spin" />
      ) : running ? (
        <Square />
      ) : (
        <Play />
      )}
      {running ? "Остановить" : "Запустить"}
    </button>
  );
  const sidebar = (
    <>
      <div className="brand">
        <img src="/logo.svg" width="35" alt="" />
        Секретарь
        <button
          className="mobile"
          onClick={() => drawer.current?.close()}
          aria-label="Закрыть меню"
        >
          <X />
        </button>
      </div>
      <nav aria-label="Панель управления">
        {groups.map(([title, items]) => (
          <div key={title}>
            <span>{title}</span>
            {items.map((page) => {
              const [name, Icon] = tabs[page];
              return (
                <a
                  key={page}
                  aria-current={tab === page ? "page" : undefined}
                  href={"#" + page}
                  onClick={() => drawer.current?.close()}
                >
                  <Icon />
                  {name}
                  {page === "access" &&
                    (!state.hasPassword || state.initialPassword) && (
                      <i title="Задайте пароль" />
                    )}
                </a>
              );
            })}
          </div>
        ))}
      </nav>
      <div className="account">
        <span className="avatar">A</span>
        <div>
          admin<small>Администратор</small>
        </div>
        <button
          onClick={() => {
            drawer.current?.close();
            logout();
          }}
          title="Выйти из панели"
          aria-label="Выйти из панели"
        >
          <LogOut />
        </button>
      </div>
    </>
  );
  return (
    <div className="shell">
      <aside className="rail">{sidebar}</aside>
      <dialog
        ref={drawer}
        className="drawer"
        onClick={(e) => {
          if (e.target === drawer.current) drawer.current.close();
        }}
      >
        <div className="rail">{sidebar}</div>
      </dialog>
      <main className="workspace">
        <header className="topbar">
          <button
            className="mobile"
            aria-label="Открыть меню"
            onClick={() => drawer.current?.showModal()}
          >
            <Menu />
          </button>
          <h1>{pageTitle}</h1>
          {state.preview && <span className="preview-tag">Локально</span>}
          <div className="live">
            <i className={offline ? "red" : "green"} />
            <span>{offline ? "Нет связи" : "Обновлено " + updated}</span>
          </div>
          <button
            title="Обновить данные"
            aria-label="Обновить данные"
            className="reload"
            disabled={refreshing}
            onClick={async () => {
              setRefreshing(true);
              if (tab === "finance" && hasDeepSeek) {
                try {
                  await api("finance/refresh", {});
                } catch (e) {
                  notify((e as Error).message, true);
                }
              }
              await refresh();
              setTimeout(() => setRefreshing(false), 500);
            }}
          >
            <RefreshCw className={refreshing ? "spin" : ""} />
          </button>
        </header>
        {offline && (
          <p className="warning">
            Нет связи с сервером. Показаны последние доступные данные.
          </p>
        )}
        {tab === "overview" ? (
          <Dashboard
            state={state}
            status={status}
            online={online}
            control={control}
          />
        ) : tab === "finance" ? (
          <Finance
            data={state.finance}
            connected={hasDeepSeek}
            onPeriod={(days) => {
              financeDays.current = days;
              refresh();
            }}
          />
        ) : tab === "maintenance" || tab === "updates" ? (
          <HostPage
            key={tab}
            updates={tab === "updates"}
            state={state}
            offline={offline}
            notify={notify}
            refresh={refresh}
          />
        ) : tab === "monitor" ? (
          <>
            <Diagnosis state={state} offline={offline} />
            <SystemMonitor data={state.monitor} />
          </>
        ) : tab === "docker" ? (
          <DockerMonitor
            fleet={state.fleet}
            offline={offline}
            refresh={refresh}
            notify={notify}
            telegramReady={
              online &&
              state.config.admin_enabled &&
              state.config.admin_sources !== "server"
            }
          />
        ) : tab === "alerts" ? (
          <Alerts
            state={state}
            notify={notify}
            refresh={refresh}
            offline={offline}
          />
        ) : tab === "events" ? (
          <Journal events={state.events} />
        ) : (
          <div className={tab === "admin" ? "settings admin-page" : "settings"}>
            {tab === "telegram" && state.hasToken && !state.pairing && (
              <div className="botbar">
                <strong>@{state.config.username}</strong>
                <span className={online ? "status green" : "status"}>
                  <i />
                  {status}
                </span>
                {control}
              </div>
            )}
            {tab === "access" ? (
              <Access state={state} refresh={refresh} notify={notify} />
            ) : (
              <Panels
                key={tab}
                tab={tab}
                state={state}
                notify={notify}
                refresh={refresh}
              />
            )}
          </div>
        )}
        {notice.text && (
          <div
            role="status"
            className={"toast " + (notice.error ? "error" : "")}
          >
            {notice.error ? <AlertCircle /> : <CheckCircle />}
            {notice.text}
          </div>
        )}
      </main>
    </div>
  );
}
createRoot(document.getElementById("root")!).render(<App />);

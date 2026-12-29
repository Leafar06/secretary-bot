import { useState, useEffect, useRef, FormEvent } from "react";
import { createRoot } from "react-dom/client";
import {
  Send,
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
  KeyRound,
} from "lucide-react";
import "@fontsource-variable/onest";
import "./style.css";
import { api, State, LoginRequired } from "./api";
import { Panels } from "./panels";

const tabs = {
  telegram: ["Telegram", Send],
  ai: ["Нейросеть", BrainCircuit],
  persona: ["Поведение", SlidersHorizontal],
  access: ["Доступ", ShieldCheck],
} as const;
export type Tab = keyof typeof tabs;
const current = (): Tab =>
  Object.hasOwn(tabs, location.hash.slice(1))
    ? (location.hash.slice(1) as Tab)
    : "telegram";
function Login({ onLogin }: { onLogin: () => Promise<void> }) {
  const [byCode, mode] = useState(
    localStorage.getItem("signInMethod") === "code",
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
                  Отправьте <code>/login</code> боту в личном чате с аккаунта
                  владельца. Код действует 5 минут.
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
      const next = await api<State>("state");
      if (seq === serial.current) {
        set(next);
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
      window.scrollTo(0, 0);
    };
    window.addEventListener("hashchange", change);
    refresh();
    const t = setInterval(() => {
      if (!locked) refresh();
    }, 5000);
    const focus = () => {
      if (!locked) refresh();
    };
    window.addEventListener("focus", focus);
    return () => {
      clearInterval(t);
      window.removeEventListener("focus", focus);
      window.removeEventListener("hashchange", change);
    };
  }, [locked]);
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
  if (locked) return <Login onLogin={refresh} />;
  if (!state)
    return (
      <main>
        <p>
          {offline
            ? "Нет связи с сервером. Проверьте Docker и запустите start.cmd."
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
  return (
    <main>
      <header>
        <img src="/logo.svg" width="36" alt="" />
        Секретарь
        <span className={online ? "status green" : "status"}>
          <i />
          {offline
            ? "Нет связи"
            : !state
              ? "Загрузка"
              : state.pairing
                ? "Привязка"
                : online
                  ? "Бот запущен"
                  : state.status === "retry"
                    ? "Переподключение"
                    : state.hasToken
                      ? "Бот остановлен"
                      : "Не подключён"}
        </span>
        {state?.hasToken && !state.pairing && (
          <button
            className="soft control"
            disabled={busy || offline}
            onClick={start}
          >
            {busy ? (
              <LoaderCircle className="spin" />
            ) : running ? (
              <Square />
            ) : (
              <Play />
            )}
            {running ? "Остановить" : "Запустить"}
          </button>
        )}
        <button
          className="logout"
          onClick={logout}
          title="Выйти из панели"
          aria-label="Выйти из панели"
        >
          <LogOut />
        </button>
      </header>
      <section className="hero">
        <div className="art">
          <img src="/assistant.png" alt="" />
        </div>
        <h1>Настройки бота</h1>
        <p>
          {state?.config.username
            ? "@" + state.config.username
            : "Подключите Telegram и выберите нейросеть"}
        </p>
      </section>
      <nav>
        {(Object.keys(tabs) as Tab[]).map((page) => {
          const [name, Icon] = tabs[page];
          return (
            <a
              key={page}
              className={tab === page ? "active" : ""}
              href={"#" + page}
            >
              <Icon />
              {name}
              {page === "ai" && !state?.hasKey && <i title="Нет ключа" />}
            </a>
          );
        })}
      </nav>
      {offline && (
        <p className="warning">
          Нет связи с сервером. Проверьте Docker и запустите start.cmd.
        </p>
      )}
      {(!state.hasPassword || state.initialPassword) && tab !== "access" && (
        <a href="#access" className="hint">
          {state.initialPassword
            ? "Сменить стандартный пароль →"
            : "Задать пароль для входа под логином admin →"}
        </a>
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
      {notice.text && (
        <div role="status" className={"toast " + (notice.error ? "error" : "")}>
          {notice.error ? <AlertCircle /> : <CheckCircle />}
          {notice.text}
        </div>
      )}
    </main>
  );
}
createRoot(document.getElementById("root")!).render(<App />);

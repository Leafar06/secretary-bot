import { useState, useEffect, FormEvent } from "react";
import {
  ExternalLink,
  RefreshCw,
  Save,
  LoaderCircle,
  Users,
  Send,
  CheckCircle,
  ChevronDown,
  UserRoundCheck,
  BookOpen,
} from "lucide-react";
import { api, Config, State, Notify } from "./api";
import { ContactSettings, MemorySettings } from "./memory";
import { PresetDialog } from "./presets";
import { AdminSettings, ReportPreview } from "./administrator";

const prompts = [
  [
    "admin_prompt",
    "Промпт администратора",
    "/prompt_admin",
    "Задайте язык, стиль и порядок разбора показателей.",
  ],
  [
    "secretary_prompt",
    "Ответы от моего имени",
    "/prompt_secretary",
    "Для собеседников в личных чатах, подключённых к секретарю.",
  ],
  [
    "owner_prompt",
    "Личный чат со мной",
    "/prompt_me",
    "Только когда вы пишете боту напрямую со своего аккаунта.",
  ],
  [
    "prompt",
    "Другие пользователи и группы",
    "/prompt",
    "Для остальных пользователей бота и всех сообщений в группах.",
  ],
] as const;
type PromptKey = (typeof prompts)[number][0];
type PromptEdits = Partial<Record<PromptKey, { base: string; text: string }>>;

function adminOptions(cfg: Config) {
  const { admin_enabled, admin_sources, admin_ai, admin_private } = cfg;
  return { admin_enabled, admin_sources, admin_ai, admin_private };
}

function voiceOptions(cfg: Config) {
  const { voice_mode, voice_minutes, search_mode } = cfg;
  return { voice_mode, voice_minutes, search_mode };
}

const providers: Record<string, [string, string]> = {
  openrouter: ["OpenRouter", "openrouter/free"],
  openai: ["OpenAI", "gpt-4o-mini"],
  anthropic: ["Anthropic · Claude", ""],
  gemini: ["Google Gemini", ""],
  deepseek: ["DeepSeek", ""],
  groq: ["Groq", ""],
  mistral: ["Mistral AI", ""],
  custom: ["Свой API", ""],
};
type Props = {
  tab: "telegram" | "ai" | "persona" | "admin";
  state: State;
  notify: Notify;
  refresh: () => Promise<void>;
};
export function Panels({ tab, state, notify, refresh }: Props) {
  const cfg = state.config;
  const [draft, set] = useState(cfg);
  const [adminBase, setAdminBase] = useState(() => adminOptions(cfg));
  const [voiceBase, setVoiceBase] = useState(() => voiceOptions(cfg));
  const voiceConflict =
    tab === "ai" &&
    (voiceBase.search_mode !== cfg.search_mode ||
      voiceBase.voice_mode !== cfg.voice_mode ||
      voiceBase.voice_minutes !== cfg.voice_minutes);
  const adminConflict =
    tab === "admin" &&
    (Object.keys(adminBase) as (keyof typeof adminBase)[]).some(
      (key) => cfg[key] !== adminBase[key],
    );
  const [edits, setEdits] = useState<PromptEdits>({});
  const [library, openLibrary] = useState<{
    key: PromptKey;
    label: string;
    text: string;
    base: string;
  }>();
  function hasConflict(key: PromptKey) {
    const edit = edits[key];
    return !!edit && edit.base !== cfg[key] && edit.text !== cfg[key];
  }
  function updatePrompt(
    key: PromptKey,
    text: string,
    base = edits[key]?.base ?? cfg[key],
  ) {
    setEdits((old) => ({
      ...old,
      [key]: text === cfg[key] ? undefined : { base, text },
    }));
  }
  const [secret, input] = useState("");
  const [ownerCode, setOwnerCode] = useState("");
  const [busy, wait] = useState(false);
  const [models, list] = useState<string[]>([]);
  const tg = tab === "telegram",
    ai = tab === "ai",
    pairing = state.pairing;
  const running = state.status !== "off";
  const secretary = state.secretary;
  const custom = draft.provider === "custom";
  const same =
    draft.provider === cfg.provider &&
    (!custom ||
      (draft.base_url === cfg.base_url && draft.protocol === cfg.protocol));
  const connected = state.hasKey && same;
  const endpoint = {
    provider: draft.provider,
    base_url: custom ? draft.base_url.trim() : "",
    protocol: custom ? draft.protocol : "chat",
    ...(secret.trim() ? { key: secret.trim() } : {}),
  };
  useEffect(() => {
    if (tg) set((d) => ({ ...d, owner_username: cfg.owner_username }));
  }, [tg, cfg.owner_username]);
  async function run(task: () => Promise<void>) {
    wait(true);
    try {
      await task();
    } catch (e) {
      notify((e as Error).message, true);
    } finally {
      await refresh();
      wait(false);
    }
  }
  function submit(e: FormEvent) {
    e.preventDefault();
    if (tg && state.telegramProofRequired) {
      run(async () => {
        try {
          await api("login", { code: ownerCode });
          notify("Аккаунт подтверждён на 5 минут.");
        } finally {
          setOwnerCode("");
        }
      });
      return;
    }
    if (
      tg &&
      state.hasToken &&
      !confirm(
        "Сменить привязку? При подтверждении другого владельца пароль admin сбросится и все сеансы завершатся. Новый владелец сможет войти по коду.",
      )
    )
      return;
    const {
      owner_username,
      name,
      welcome,
      model,
      temperature,
      max_tokens,
      limit,
      daily_requests,
    } = draft;
    const changed: Partial<Record<PromptKey, string>> = {};
    const previousPrompts: Partial<Record<PromptKey, string>> = {};
    for (const [key] of prompts) {
      const edit = edits[key];
      if (edit && edit.text !== cfg[key]) {
        changed[key] = edit.text;
        previousPrompts[key] = edit.base;
      }
    }
    const voice: ReturnType<typeof voiceOptions> = {
      search_mode: draft.provider === "deepseek" ? draft.search_mode : "owner",
      voice_mode: draft.provider === "deepseek" ? draft.voice_mode : "off",
      voice_minutes: draft.voice_minutes || cfg.voice_minutes,
    };
    const body = {
      telegram: {
        owner_username,
        ...(secret.trim() ? { token: secret.trim() } : {}),
      },
      ai: {
        ...endpoint,
        model,
        temperature,
        max_tokens,
        limit,
        daily_requests,
        ...voice,
        previousVoice: voiceBase,
      },
      persona: {
        name,
        welcome,
        ...changed,
        previousPrompts,
      },
      admin: {
        ...adminOptions(draft),
        previousAdmin: adminBase,
        ...changed,
        previousPrompts,
      },
    };
    run(async () => {
      await api("settings/" + tab, body[tab]);
      if (tab === "admin") setAdminBase(adminOptions(draft));
      if (ai) setVoiceBase(voice);
      input("");
      setEdits({});
      notify(
        tg
          ? "Подтвердите аккаунт в Telegram."
          : ai
            ? "Настройки сохранены. Напишите боту в Telegram для проверки."
            : "Настройки сохранены",
      );
    });
  }
  function remove() {
    if (
      !confirm(
        tg
          ? "Отключить Telegram и удалить токен? Другие сеансы будут завершены. Для входа без Telegram используйте пароль или scripts/login.cmd."
          : "Удалить сохранённый ключ нейросети?",
      )
    )
      return;
    run(async () => {
      await api("settings/" + tab, tg ? { token: "" } : { key: "" });
      if (ai) {
        set((old) => ({ ...old, voice_mode: "off", search_mode: "owner" }));
        setVoiceBase({ search_mode: "owner", voice_mode: "off", voice_minutes: cfg.voice_minutes });
      }
      input("");
      notify("Подключение удалено");
    });
  }
  function checkSecretary(enable: boolean) {
    run(async () => {
      await api(
        "telegram/secretary?action=" + (enable ? "enable" : "check"),
        {},
      );
      notify("Настройки Telegram проверены.");
    });
  }
  function groups(enable: boolean) {
    if (
      enable &&
      !confirm(
        "Разрешить боту вступать в группы и получать все сообщения в них? В нейросеть будут передаваться только обращения к боту и контекст разговора с ним.",
      )
    )
      return;
    run(async () => {
      await api("telegram/groups?action=" + (enable ? "enable" : "check"), {});
      notify(
        enable
          ? "Добавьте бота в группу заново, чтобы настройки вступили в силу."
          : "Статус обновлён",
      );
    });
  }
  const owner = cfg.owner_username
    ? "@" + cfg.owner_username
    : "Аккаунт привязан";
  if (tg && pairing)
    return (
      <section className="card">
        <h2>Подтвердите аккаунт @{pairing.username}</h2>
        {pairing.url ? (
          <p>
            Откройте @{pairing.bot} и нажмите «Запустить». Ссылка действует 10
            минут. Выход из панели отменяет привязку. Не пересылайте ссылку.
          </p>
        ) : (
          <p>Откройте ссылку в том браузере, где вы начали привязку.</p>
        )}
        {state.error && <p className="warning">{state.error}</p>}
        <div className="actions">
          {pairing.url && (
            <a
              className="primary"
              href={pairing.url}
              target="_blank"
              rel="noreferrer"
            >
              Открыть Telegram <ExternalLink />
            </a>
          )}
          <button className="soft" onClick={refresh}>
            Проверить статус
          </button>
          <button
            disabled={busy}
            onClick={() =>
              run(async () => {
                await api("telegram/stop", {});
                notify("Привязка отменена");
              })
            }
          >
            Отменить
          </button>
        </div>
      </section>
    );
  return (
    <>
      {tg && (
        <>
          {state.preview && (
            <p className="warning">
              Это локальная копия. Для проверки используйте отдельного бота.
              Рабочий токен уже может использоваться на сервере.
            </p>
          )}
          {state.error && <p className="warning">{state.error}</p>}
          {state.hasToken && (
            <section className="card">
              <div className="row">
                <div className="box">
                  <Send />
                </div>
                <div>
                  <small>Владелец</small>
                  <h2>{owner}</h2>
                </div>
                <a
                  className="soft"
                  href={"https://t.me/" + cfg.username}
                  target="_blank"
                  rel="noreferrer"
                >
                  Открыть бота <ExternalLink />
                </a>
              </div>
              <p>
                Писать боту может каждый. Менять настройки командами можете
                только вы в личном чате.
              </p>
              {!state.hasKey && (
                <a href="#ai" className="hint">
                  Подключите нейросеть, чтобы бот отвечал на вопросы →
                </a>
              )}
            </section>
          )}
          {state.hasToken && (
            <section className="card">
              <h2>
                <UserRoundCheck /> Режим секретаря
              </h2>
              <p>
                В выбранных личных чатах бот передаёт входящий текст нейросети и
                отвечает от вашего имени. Доступ к чатам, ответы и отметки о
                прочтении настраиваются в Telegram.
              </p>
              {!running ? (
                <p>Запустите бота, чтобы принимать сообщения.</p>
              ) : state.canConnect === false ? (
                <p className="warning">
                  Включите режим секретаря для @{cfg.username}, затем подключите
                  его к своему аккаунту в Telegram.
                </p>
              ) : !secretary ? (
                <p>
                  Ждём подключения или первого входящего сообщения. Если @
                  {cfg.username} уже подключён, попросите собеседника написать
                  вам в разрешённый личный чат.
                </p>
              ) : !secretary.enabled ? (
                <p className="warning">
                  Секретарь отключён в настройках аккаунта Telegram.
                </p>
              ) : (
                <>
                  <small className="green">
                    <CheckCircle /> Аккаунт подключён
                  </small>
                  <p>
                    Ответы — {secretary.canReply ? "разрешены" : "отключены"}.
                    Отметки о прочтении —{" "}
                    {secretary.canRead ? "разрешены" : "отключены"}.
                  </p>
                </>
              )}
              {state.secretaryError && (
                <p className="warning">{state.secretaryError}</p>
              )}
              {state.aiError && <p className="warning">{state.aiError}</p>}
              <div className="actions">
                {state.canConnect === false && (
                  <button
                    disabled={busy}
                    className="soft"
                    onClick={() => checkSecretary(true)}
                  >
                    Включить режим секретаря
                  </button>
                )}
                <button disabled={busy} onClick={() => checkSecretary(false)}>
                  <RefreshCw /> Проверить настройки Telegram
                </button>
              </div>
            </section>
          )}
          {state.hasToken && (
            <section className="card groups">
              <h2>
                <Users />
                Групповые чаты
              </h2>
              <p>
                В группах бот отвечает от своего имени. Напишите{" "}
                <strong>@{cfg.username} ваш вопрос</strong> или нажмите
                «Ответить» на сообщении бота. Повторно упоминать его не нужно.
              </p>
              <p>
                В группе указывайте имя бота сразу после команды, например{" "}
                <code>/ask@{cfg.username} ваш вопрос</code>.
              </p>
              {state.canJoin === false && (
                <p className="warning">Добавление бота в группы отключено.</p>
              )}
              {state.canRead === false && (
                <p className="warning">
                  Telegram может скрывать обычные упоминания. Для их получения
                  боту нужен доступ ко всем сообщениям группы. После изменения
                  добавьте бота в группу заново.
                </p>
              )}
              {state.canRead && state.canJoin && (
                <small className="green">
                  <CheckCircle /> Бот может получать упоминания
                </small>
              )}
              <div className="actions">
                {state.canJoin !== false && (
                  <a
                    className="primary"
                    target="_blank"
                    rel="noreferrer"
                    href={"https://t.me/" + cfg.username + "?startgroup=true"}
                  >
                    Добавить в группу <ExternalLink />
                  </a>
                )}
                {(state.canJoin === false || state.canRead === false) && (
                  <button
                    disabled={busy}
                    className="soft"
                    onClick={() => groups(true)}
                  >
                    Включить упоминания
                  </button>
                )}
                <button disabled={busy} onClick={() => groups(false)}>
                  <RefreshCw />
                  Проверить
                </button>
              </div>
            </section>
          )}
        </>
      )}
      <form className="card" onSubmit={submit}>
        <fieldset disabled={busy}>
          {tg && (
            <details open={!state.hasToken}>
              <summary>
                {state.hasToken
                  ? "Сменить аккаунт или токен"
                  : "Подключение Telegram"}
                <ChevronDown />
              </summary>
              {state.telegramProofRequired ? (
                <>
                  {state.hasToken ? (
                    <p>
                      Для смены аккаунта, токена или отключения Telegram
                      подтвердите, что вы владелец. Отправьте{" "}
                      <code>/login</code> боту в личном чате. Если бот выключен,
                      запустите его или получите код в терминале из папки
                      проекта.
                    </p>
                  ) : (
                    <p>
                      Для подключения Telegram подтвердите доступ к этой
                      установке. Получите код в терминале из папки проекта.
                    </p>
                  )}
                  <p>
                    <code>
                      {state.preview
                        ? "docker compose -p secretary-preview -f compose.yaml -f deploy/compose.preview.yaml exec -T secretary python auth.py"
                        : "docker compose exec -T secretary python auth.py"}
                    </code>
                  </p>
                  <label>
                    Одноразовый код
                    <input
                      inputMode="numeric"
                      autoComplete="one-time-code"
                      placeholder="8 цифр"
                      pattern="[0-9]{8}"
                      maxLength={8}
                      required
                      value={ownerCode}
                      onChange={(e) => setOwnerCode(e.target.value)}
                    />
                  </label>
                  <div className="actions">
                    <button className="primary">Подтвердить</button>
                  </div>
                </>
              ) : running ? (
                <p>Остановите бота кнопкой вверху, чтобы изменить привязку.</p>
              ) : (
                <>
                  <label>
                    Токен бота
                    <input
                      type="password"
                      required={!state.hasToken}
                      value={secret}
                      onChange={(e) => input(e.target.value)}
                      placeholder={
                        state.hasToken ? "Токен сохранён" : "123456789:AA…"
                      }
                      autoComplete="new-password"
                    />
                  </label>
                  <small>
                    Получите токен в{" "}
                    <a
                      href="https://t.me/BotFather"
                      target="_blank"
                      rel="noreferrer"
                    >
                      @BotFather
                    </a>{" "}
                    по команде /newbot.
                  </small>
                  <label>
                    Ваш username в Telegram
                    <input
                      required
                      placeholder="@username"
                      maxLength={33}
                      value={draft.owner_username}
                      onChange={(e) =>
                        set({ ...draft, owner_username: e.target.value })
                      }
                    />
                  </label>
                  <small>
                    Имя вашего личного аккаунта. Подтвердите его по одноразовой
                    ссылке.
                  </small>
                  <div className="actions">
                    <button className="primary">
                      <Send />
                      Привязать аккаунт
                    </button>
                    {state.hasToken && (
                      <button className="red" type="button" onClick={remove}>
                        Отключить
                      </button>
                    )}
                  </div>
                </>
              )}
            </details>
          )}
          {ai && (
            <>
              <h2>Подключение нейросети</h2>
              {voiceConflict && (
                <div className="warning" role="alert">
                  В другом окне изменились настройки голосовых или поиска. Загрузите их
                  перед сохранением. Остальные поля останутся как есть.
                  <button
                    type="button"
                    className="soft control"
                    onClick={() => {
                      setVoiceBase(voiceOptions(cfg));
                      set((old) => ({ ...old, ...voiceOptions(cfg) }));
                    }}
                  >
                    Обновить настройки
                  </button>
                </div>
              )}
              {state.aiError && <p className="warning">{state.aiError}</p>}
              <label>
                Провайдер
                <select
                  value={draft.provider}
                  onChange={(e) => {
                    const provider = e.target.value;
                    input("");
                    list([]);
                    set({
                      ...draft,
                      provider,
                      search_mode: provider === cfg.provider ? cfg.search_mode : "owner",
                      voice_mode: provider === cfg.provider ? cfg.voice_mode : "off",
                      protocol:
                        provider === cfg.provider ? cfg.protocol : "chat",
                      base_url: provider === cfg.provider ? cfg.base_url : "",
                      model:
                        provider === cfg.provider
                          ? cfg.model
                          : providers[provider][1],
                    });
                  }}
                >
                  {Object.entries(providers).map(([id, [name]]) => (
                    <option key={id} value={id}>
                      {name}
                    </option>
                  ))}
                </select>
              </label>
              {custom && (
                <>
                  <label>
                    Формат API
                    <select
                      value={draft.protocol}
                      onChange={(e) => {
                        input("");
                        list([]);
                        set({ ...draft, protocol: e.target.value });
                      }}
                    >
                      <option value="chat">OpenAI Chat Completions</option>
                      <option value="responses">OpenAI Responses</option>
                      <option value="messages">Anthropic Messages</option>
                    </select>
                  </label>
                  <label>
                    Базовый URL
                    <input
                      required
                      type="url"
                      placeholder="https://api.example.com/v1"
                      value={draft.base_url}
                      onChange={(e) => {
                        input("");
                        list([]);
                        set({ ...draft, base_url: e.target.value });
                      }}
                    />
                  </label>
                  <small>
                    Введите доверенный HTTPS-адрес до /
                    {draft.protocol === "chat"
                      ? "chat/completions"
                      : draft.protocol}
                    . Сюда отправятся ключ и запросы.
                  </small>
                </>
              )}
              <label>
                API-ключ
                <input
                  required={!connected}
                  type="password"
                  autoComplete="new-password"
                  placeholder={
                    connected
                      ? "Ключ сохранён · введите новый для замены"
                      : "Вставьте ключ выбранного сервиса"
                  }
                  value={secret}
                  onChange={(e) => input(e.target.value)}
                />
              </label>
              <label>
                Модель
                <input
                  required
                  list="models"
                  placeholder="Укажите ID модели"
                  value={draft.model}
                  onFocus={(e) => e.target.select()}
                  onChange={(e) => set({ ...draft, model: e.target.value })}
                />
              </label>
              <datalist id="models">
                {models.map((id) => (
                  <option key={id} value={id} />
                ))}
              </datalist>
              <button
                type="button"
                className="list"
                onClick={() =>
                  run(async () => {
                    const items = await api<string[]>("models", endpoint);
                    list(items);
                    notify(
                      items.length
                        ? "Список загружен. Очистите поле модели для выбора."
                        : "Каталог пуст. Введите модель вручную.",
                    );
                  })
                }
              >
                <RefreshCw />
                Загрузить список моделей
              </button>
              <p>
                Все пользователи расходуют ваш баланс. Установите лимит на ключе
                у провайдера.
              </p>
              {draft.provider === "deepseek" && (
                <section className="more">
                  <h2>Поиск в интернете</h2>
                  <label>
                    Кто может использовать /search
                    <select
                      value={draft.search_mode}
                      onChange={(e) =>
                        set({ ...draft, search_mode: e.target.value as Config["search_mode"] })
                      }
                    >
                      <option value="off">Никто</option>
                      <option value="owner">Только я в личке с ботом</option>
                      <option value="groups">Я в личке и все участники групп</option>
                      <option value="all">Все в личке и группах</option>
                    </select>
                  </label>
                  <small>
                    Отправьте <code>/search запрос</code> в личке или{" "}
                    <code>/search@{cfg.username || "имя_бота"} запрос</code> в группе.
                    DeepSeek Flash получит только запрос. Найденный текст расходует
                    токены. Секретарь поиск не использует.
                  </small>
                </section>
              )}
              {draft.provider === "deepseek" && (
                <section className="more">
                  <h2>Голосовые сообщения</h2>
                  <small>
                    Записи до 2 минут и 8 МиБ отправляются в DeepSeek. Распознавание
                    оплачивается по длительности, ответ модели — по токенам.
                    Используется тот же ключ.
                  </small>
                  <label>
                    Где распознавать речь
                    <select
                      value={draft.voice_mode}
                      onChange={(e) =>
                        set({ ...draft, voice_mode: e.target.value as Config["voice_mode"] })
                      }
                    >
                      <option value="off">Выключено</option>
                      <option value="owner">Только в моей личке с ботом</option>
                      <option value="chats">Личные чаты с ботом и группы</option>
                      <option value="secretary">Только в режиме секретаря</option>
                      <option value="all">Все чаты, включая секретаря</option>
                    </select>
                  </label>
                  {draft.voice_mode === "off" ? (
                    <small>
                      Бот не скачивает запись и бесплатно отвечает «Сейчас я не
                      отвечаю на голосовые сообщения. Напишите, пожалуйста,
                      текстом».
                    </small>
                  ) : (
                    <label>
                      Общий лимит в день, минут
                      <input
                        type="number"
                        min={1}
                        max={1440}
                        required
                        value={draft.voice_minutes || ""}
                        onChange={(e) =>
                          set({ ...draft, voice_minutes: +e.target.value })
                        }
                      />
                    </label>
                  )}
                  <small>
                    Учтено сегодня по времени сервера — {Math.floor(state.voiceSeconds / 60)} мин{" "}
                    {state.voiceSeconds % 60} с. Бот не сохраняет аудио. Расшифровка
                    попадает в память чата, если она включена.
                  </small>
                </section>
              )}
              <details className="more">
                <summary>
                  Лимиты и температура
                  <ChevronDown />
                </summary>
                <div className="grid">
                  <label>
                    Запросов в день
                    <input
                      type="number"
                      min={0}
                      max={1000000}
                      required
                      value={draft.daily_requests}
                      onChange={(e) =>
                        set({ ...draft, daily_requests: +e.target.value })
                      }
                    />
                  </label>
                  {draft.provider === "openrouter" && (
                    <label>
                      Лимит OpenRouter в день, $
                      <input
                        type="number"
                        min={0}
                        max={10000}
                        step="0.01"
                        required
                        value={draft.limit}
                        onChange={(e) =>
                          set({ ...draft, limit: +e.target.value })
                        }
                      />
                    </label>
                  )}
                </div>
                <small>0 — без лимита. Лимит проверяется перед запросом.</small>
                <div className="grid">
                  <label>
                    Токенов на ответ
                    <input
                      type="number"
                      required
                      min={64}
                      max={8192}
                      value={draft.max_tokens || ""}
                      onChange={(e) =>
                        set({ ...draft, max_tokens: +e.target.value })
                      }
                    />
                  </label>
                </div>
                {!["openai", "anthropic"].includes(draft.provider) &&
                  (!custom || draft.protocol === "chat") && (
                    <label>
                      Температура · {draft.temperature}
                      <input
                        type="range"
                        min={0}
                        max={2}
                        step={0.1}
                        value={draft.temperature}
                        onChange={(e) =>
                          set({ ...draft, temperature: +e.target.value })
                        }
                      />
                    </label>
                  )}
              </details>
            </>
          )}
          {tab === "admin" && (
            <>
              {adminConflict && (
                <div className="warning" role="alert">
                  Настройки изменились в другой вкладке. Обновите переключатели
                  и источник данных. Черновик промпта сохранится.
                  <button
                    type="button"
                    className="soft control"
                    onClick={() => {
                      setAdminBase(adminOptions(cfg));
                      set(cfg);
                    }}
                  >
                    Обновить форму
                  </button>
                </div>
              )}
              <AdminSettings draft={draft} set={set} state={state} />
            </>
          )}
          {tab === "persona" && (
            <>
              <h2>Поведение бота</h2>
              <label>
                Имя ассистента
                <input
                  required
                  maxLength={36}
                  value={draft.name}
                  onChange={(e) => set({ ...draft, name: e.target.value })}
                />
              </label>
              <label>
                Приветствие по /start
                <textarea
                  required
                  rows={2}
                  maxLength={500}
                  value={draft.welcome}
                  onChange={(e) => set({ ...draft, welcome: e.target.value })}
                />
              </label>
              <h2 className="more">Системные промпты</h2>
            </>
          )}
          {(tab === "persona" || tab === "admin") && (
            <>
              {prompts.map(([key, label, command, description]) => {
                if ((key === "admin_prompt") !== (tab === "admin")) return null;
                const text = edits[key]?.text ?? cfg[key];
                return (
                  <div key={key} className="prompt-field">
                    <div className="row">
                      <label htmlFor={key}>{label}</label>
                      <button
                        className="soft control"
                        type="button"
                        aria-haspopup="dialog"
                        onClick={() =>
                          openLibrary({
                            key,
                            label,
                            text,
                            base: edits[key]?.base ?? cfg[key],
                          })
                        }
                      >
                        <BookOpen /> Шаблоны
                      </button>
                    </div>
                    <small id={key + "-hint"}>{description}</small>
                    <textarea
                      id={key}
                      aria-describedby={key + "-hint"}
                      required
                      rows={4}
                      maxLength={8000}
                      value={text}
                      onChange={(e) => updatePrompt(key, e.target.value)}
                    />
                    <small className="prompt-info">
                      <code>{command}</code>
                      {text !== cfg[key] && (
                        <button
                          type="button"
                          onClick={() => updatePrompt(key, cfg[key])}
                        >
                          Вернуть сохранённый
                        </button>
                      )}
                      <span>{Array.from(text).length}/8000</span>
                    </small>
                    {hasConflict(key) && (
                      <div className="warning">
                        Этот промпт изменён в другом окне или в Telegram.
                        Сохранённая версия
                        <p style={{ whiteSpace: "pre-wrap" }}>{cfg[key]}</p>
                        <div className="actions">
                          <button
                            type="button"
                            onClick={() => updatePrompt(key, cfg[key])}
                          >
                            Принять сохранённый
                          </button>
                          <button
                            type="button"
                            onClick={() => updatePrompt(key, text, cfg[key])}
                          >
                            Оставить черновик
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                );
              })}
              {tab === "persona" && (
                <details className="more">
                  <summary>
                    Команды владельца
                    <ChevronDown />
                  </summary>
                  <p>
                    В личке откройте /presets и выберите шаблон. Примените его
                    через /save или отмените через /cancel. Команда /keep
                    название сохранит черновик как новый шаблон.
                  </p>
                  <p>
                    Отправьте боту в личку команду под нужным полем, чтобы
                    увидеть промпт. Для замены добавьте текст после команды,
                    например «/prompt_me Отвечай кратко». Дополните черновик
                    через /append, сохраните через /save или отмените через
                    /cancel.
                  </p>
                </details>
              )}
            </>
          )}
          {!tg && (
            <div className="actions">
              <button
                className="primary"
                disabled={
                  voiceConflict || adminConflict || prompts.some(([key]) => hasConflict(key))
                }
              >
                {busy ? <LoaderCircle className="spin" /> : <Save />}Сохранить
              </button>
              {ai && connected && (
                <button type="button" className="red" onClick={remove}>
                  Отключить нейросеть
                </button>
              )}
            </div>
          )}
        </fieldset>
      </form>
      {tab === "admin" && <ReportPreview source={draft.admin_sources} />}
      {library && (
        <PresetDialog
          field={library.key}
          label={library.label}
          text={library.text}
          close={() => openLibrary(undefined)}
          insert={(next) => {
            updatePrompt(library.key, next, library.base);
            openLibrary(undefined);
            notify(
              "Шаблон вставлен. Нажмите «Сохранить», чтобы применить промпт.",
            );
          }}
        />
      )}
      {ai && <MemorySettings cfg={cfg} notify={notify} refresh={refresh} />}
      {tab === "persona" && <ContactSettings notify={notify} />}
    </>
  );
}

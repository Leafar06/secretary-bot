import { useEffect, useRef, useState } from "react";
import { BookOpen, Check, Copy, Pencil, Plus, Trash2, X } from "lucide-react";
import { api } from "./api";

type Preset = {
  id: string;
  field: string;
  name: string;
  text: string;
};
type Props = {
  field: string;
  label: string;
  text: string;
  insert: (text: string) => void;
  close: () => void;
};

export function PresetDialog({ field, label, text, insert, close }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [items, setItems] = useState<Preset[]>([]);
  const [draft, edit] = useState<Preset>();
  const [busy, wait] = useState(true);
  const [error, fail] = useState("");

  useEffect(() => {
    const el = dialog.current!;
    el.showModal();
    let mounted = true;
    api<Preset[]>("presets")
      .then((data) => {
        if (!mounted) return;
        const mine = data.filter((item) => item.field === field);
        setItems(mine);
        if (!mine.length) edit({ id: "", field, name: "", text: "" });
      })
      .catch((e) => {
        if (mounted) fail(e.message);
      })
      .finally(() => {
        if (mounted) wait(false);
      });
    return () => {
      mounted = false;
      el.close();
    };
  }, [field]);

  function openForm(item?: Preset) {
    fail("");
    edit(item ?? { id: "", field, name: "", text: "" });
  }

  async function save(andInsert: boolean) {
    if (!draft || busy) return;
    wait(true);
    fail("");
    try {
      const saved = await api<Preset>(
        draft.id ? "presets/" + draft.id + "/edit" : "presets",
        { field, name: draft.name, text: draft.text },
      );
      if (andInsert) {
        insert(saved.text);
      } else {
        setItems([saved, ...items.filter((p) => p.id !== saved.id)]);
        edit(undefined);
      }
    } catch (e) {
      fail((e as Error).message);
    } finally {
      wait(false);
    }
  }

  async function remove(item: Preset) {
    if (
      !confirm(
        "Удалить шаблон «" + item.name + "»? Действующий промпт сохранится.",
      )
    )
      return;
    wait(true);
    fail("");
    try {
      await api("presets/" + item.id + "/remove", {});
      setItems(items.filter((p) => p.id !== item.id));
      if (items.length === 1) openForm();
    } catch (e) {
      fail((e as Error).message);
    } finally {
      wait(false);
    }
  }

  const canSave = !busy && !!draft?.name.trim() && !!draft.text.trim();
  return (
    <dialog
      className="presets"
      ref={dialog}
      onCancel={close}
      aria-labelledby="library-title"
    >
      <div className="row">
        <h2 id="library-title">
          <BookOpen />
          {draft
            ? draft.id
              ? "Изменить шаблон"
              : "Новый шаблон"
            : "Мои шаблоны"}
        </h2>
        <button
          className="dismiss"
          type="button"
          onClick={close}
          aria-label="Закрыть"
        >
          <X />
        </button>
      </div>
      <p>{label}</p>
      {draft ? (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            save(false);
          }}
        >
          <label>
            Название шаблона
            <input
              required
              maxLength={48}
              value={draft.name}
              onChange={(e) => edit({ ...draft, name: e.target.value })}
              placeholder="Например, Выходные"
              autoFocus
            />
          </label>
          <div className="template-text-heading">
            <label htmlFor="template-text">Текст промпта</label>
            {!draft.text && !!text.trim() && (
              <button type="button" onClick={() => edit({ ...draft, text })}>
                <Copy /> Из текущего поля
              </button>
            )}
          </div>
          <textarea
            id="template-text"
            rows={6}
            required
            maxLength={8000}
            value={draft.text}
            placeholder="Напишите, как должен отвечать бот"
            onChange={(e) => edit({ ...draft, text: e.target.value })}
          />
          <small className="prompt-info">
            <span>Чтобы применить промпт, сохраните настройки в панели.</span>
            <span>{Array.from(draft.text).length}/8000</span>
          </small>
          <div className="actions">
            <button
              type="button"
              className="primary"
              disabled={!canSave}
              onClick={() => save(true)}
            >
              <Check /> Сохранить и вставить
            </button>
            <button type="submit" className="soft" disabled={!canSave}>
              Только сохранить
            </button>
            {!!items.length && (
              <button
                type="button"
                disabled={busy}
                onClick={() => {
                  edit(undefined);
                  fail("");
                }}
              >
                Назад
              </button>
            )}
          </div>
        </form>
      ) : (
        <>
          {busy && !items.length && <p>Загрузка…</p>}
          <div className="template-list">
            {items.map((item) => (
              <div className="template-row" key={item.id}>
                <button
                  className="template-insert"
                  type="button"
                  disabled={busy}
                  onClick={() => insert(item.text)}
                >
                  <span>
                    <strong>{item.name}</strong>
                    <small>{item.text}</small>
                  </span>
                  <span>Вставить</span>
                </button>
                <button
                  className="template-edit"
                  type="button"
                  disabled={busy}
                  onClick={() => openForm(item)}
                  title="Изменить"
                  aria-label={"Изменить шаблон " + item.name}
                >
                  <Pencil />
                </button>
                <button
                  className="template-edit red"
                  type="button"
                  disabled={busy}
                  onClick={() => remove(item)}
                  title="Удалить"
                  aria-label={"Удалить шаблон " + item.name}
                >
                  <Trash2 />
                </button>
              </div>
            ))}
          </div>
          <div className="actions">
            <button
              className="primary"
              type="button"
              disabled={busy}
              onClick={() => openForm()}
            >
              <Plus /> Новый шаблон
            </button>
            {text.trim() && (
              <button
                type="button"
                disabled={busy}
                onClick={() => openForm({ id: "", field, text, name: "" })}
              >
                <Copy /> Из текущего поля
              </button>
            )}
          </div>
        </>
      )}
      {error && (
        <p role="alert" className="warning">
          {error}
        </p>
      )}
    </dialog>
  );
}

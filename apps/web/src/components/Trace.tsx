// Traceability: one dialog that answers "what was this aimed at, from which source sentence, and what happened".
// It renders what the backend recorded and decides nothing: no verdict, no target and no quote is inferred here.
// A plan, an ownership check and a delivered test are three different facts and are never worded as one.
import { useEffect, useId, useRef, type ReactNode } from "react";
import { X } from "lucide-react";
import type { TraceQuote, TraceTarget } from "@contracts";
import { t, type MsgKey } from "../i18n";
import { locatorText, QUOTE_LEVEL, quoteLevel } from "./ui";

const TARGET: Record<TraceTarget["kind"], { label: MsgKey; cls: string }> = {
  original: { label: "tr.target.original", cls: "orig" },
  substitute: { label: "tr.target.substitute", cls: "sub" },
  helper: { label: "tr.target.helper", cls: "" },
  not_deployed: { label: "tr.target.not_deployed", cls: "" },
  unknown: { label: "tr.target.unknown", cls: "" },
};

/** Who picked a substitute. The one-click fill is not a person's choice. */
const CHOSEN_BY: Record<string, MsgKey> = { user_chosen: "tr.chosen.user", machine: "tr.chosen.machine", catalogue_substitute: "tr.chosen.catalogue" };

/** Original product, substitute, not deployed, or not recorded. The four never share a look. */
export function TargetTag({ target }: { target?: TraceTarget | null }) {
  const kind = target?.kind && target.kind in TARGET ? target.kind : "unknown";
  return <span className={`tag ${TARGET[kind].cls}`} data-testid={`trace-target-${kind}`}>{t(TARGET[kind].label)}</span>;
}

/** The product behind the tag, in a few words. The tag already says which kind it is. */
export function targetText(target?: TraceTarget | null): string {
  const d = [target?.deployed, target?.version].filter(Boolean).join(" ");
  switch (target?.kind) {
    case "original": case "helper": return d;
    case "substitute": return target.original ? t("tr.target.replaces", { deployed: d || "—", original: target.original }) : d;
    case "not_deployed": return target.reason ?? "";
    default: return "";
  }
}
/** The tag and the product, kept together so the tag is never read alone. */
export function TargetLine({ target }: { target?: TraceTarget | null }) {
  const text = targetText(target);
  return <><TargetTag target={target} />{text ? <> <span>{text}</span></> : null}</>;
}
/** Said once per dialog: a result on a substitute is not a result on the software it replaces. */
export function SubstituteLimit({ target }: { target?: TraceTarget | null }) {
  if (target?.kind !== "substitute") return null;
  const chosen = target.chosen_by ? CHOSEN_BY[target.chosen_by] : undefined;
  return (
    <div className="muted" style={{ fontSize: 14 }}>
      {target.original ? t("tr.target.limit", { original: target.original }) : t("tr.target.limit.bare")}
      {chosen ? ` ${t(chosen)}` : ""}
    </div>
  );
}
export const sameTarget = (a?: TraceTarget | null, b?: TraceTarget | null) =>
  !!a && !!b && a.kind === b.kind && a.deployed === b.deployed && a.original === b.original && a.version === b.version && a.chosen_by === b.chosen_by;

/** The button that opens the trace. One click from any row. */
export function TraceButton({ name, onClick }: { name: string; onClick: () => void }) {
  return <button className="small" data-testid="trace-open" aria-label={t("tr.open.aria", { name })} onClick={onClick}>{t("tr.open")}</button>;
}

export function TraceDialog({ title, status, onClose, children }: { title: ReactNode; status?: ReactNode; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  const id = useId();
  useEffect(() => { const d = ref.current; if (d && !d.open) d.showModal(); }, []);
  return (
    <dialog ref={ref} className="trace-dialog" aria-labelledby={id} data-testid="trace-dialog" onClose={onClose}
      onClick={(e) => { if (e.target === ref.current) ref.current?.close(); }}>
      <header>
        <h2 id={id} style={{ flex: 1, minWidth: 0 }}>{title}</h2>
        {status}
        <button className="quiet icon" aria-label={t("tr.close")} onClick={() => ref.current?.close()}><X size={16} /></button>
      </header>
      <div className="trace-body">{children}</div>
    </dialog>
  );
}

export function TraceSection({ title, note, children }: { title: string; note?: ReactNode; children: ReactNode }) {
  return <section><h3>{title}</h3>{note && <div className="muted" style={{ fontSize: 13, marginBottom: 6 }}>{note}</div>}{children}</section>;
}

/** Source sentences as written. A cited quote with no record is named, so the reader knows which one is missing. */
export function TraceQuotes({ quotes }: { quotes: TraceQuote[] }) {
  if (!quotes.length) return <div className="muted">{t("tr.quote.none")}</div>;
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      {quotes.map((q) => {
        if (!q.found) return <div key={q.id} className="status-FAIL">✗ {t("tr.quote.missing", { id: q.id })}</div>;
        const level = quoteLevel(q as Parameters<typeof quoteLevel>[0]);
        const m = level ? QUOTE_LEVEL[level] : undefined;
        const where = locatorText(q.locator);
        return (
          <blockquote key={q.id} className="trace-quote">
            <div>{q.quote}</div>
            <div className="muted" style={{ fontSize: 13 }}>
              <span className={m?.cls} title={m?.desc}>{m ? `${m.mark} ${m.word}` : t("quote.unchecked")}</span>
              {where ? ` · ${where}` : ""}
            </div>
          </blockquote>
        );
      })}
    </div>
  );
}

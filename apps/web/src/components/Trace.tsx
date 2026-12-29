// Traceability: one dialog that answers "what was really tested, on what, from which source sentence, and what
// happened". It renders what the backend recorded and decides nothing: no verdict, no target and no quote is
// inferred here. A result on a substitute always carries the substitute mark.
import { useEffect, useId, useRef, type ReactNode } from "react";
import { X } from "lucide-react";
import type { ScenarioIR, TraceQuote, TraceTarget } from "@contracts";
import { t, type MsgKey } from "../i18n";
import { locatorText, QUOTE_LEVEL, quoteLevel } from "./ui";

const TARGET: Record<TraceTarget["kind"], { label: MsgKey; cls: string }> = {
  original: { label: "tr.target.original", cls: "orig" },
  substitute: { label: "tr.target.substitute", cls: "sub" },
  not_deployed: { label: "tr.target.not_deployed", cls: "" },
  unknown: { label: "tr.target.unknown", cls: "" },
};

/** Original product or substitute target. The two never share a look. */
export function TargetTag({ target }: { target?: TraceTarget | null }) {
  const kind = target?.kind && target.kind in TARGET ? target.kind : "unknown";
  return <span className={`tag ${TARGET[kind].cls}`} data-testid={`trace-target-${kind}`}>{t(TARGET[kind].label)}</span>;
}

/** One sentence that says what the target is, in the words of the plan. */
export function targetText(target?: TraceTarget | null): string {
  const d = target?.deployed;
  switch (target?.kind) {
    case "original": return d ? t("tr.target.original.text", { deployed: d }) : t("tr.target.original.bare");
    case "substitute":
      return target.original && d ? t("tr.target.substitute.text", { deployed: d, original: target.original })
        : t("tr.target.substitute.bare", { deployed: d ?? "—" });
    case "not_deployed": return target.reason ? t("tr.target.not_deployed.text", { reason: target.reason }) : t("tr.target.not_deployed.bare");
    default: return t("tr.target.unknown.text");
  }
}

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
        <div style={{ flex: 1, minWidth: 0 }}>
          <div className="muted" style={{ fontSize: 13 }}>{t("tr.title")}</div>
          <h2 id={id}>{title}</h2>
        </div>
        {status}
        <button className="quiet icon" aria-label={t("tr.close")} onClick={() => ref.current?.close()}><X size={16} /></button>
      </header>
      <div className="trace-body">{children}</div>
    </dialog>
  );
}

export function TraceSection({ title, children }: { title: string; children: ReactNode }) {
  return <section><h3>{title}</h3>{children}</section>;
}

/** A target line: the tag and the sentence, kept together so the tag is never read alone. */
export function TargetLine({ target }: { target?: TraceTarget | null }) {
  return <><TargetTag target={target} /> <span>{targetText(target)}</span></>;
}

/** The source sentences behind a step, as written. `step` false: the row is not tied to an attack step. */
export function TraceQuotes({ quotes, step = true }: { quotes: TraceQuote[]; step?: boolean }) {
  if (!step) return <div className="muted">{t("tr.quote.noStep")}</div>;
  if (!quotes.length) return <div className="muted">{t("tr.quote.none")}</div>;
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      {quotes.map((q) => {
        if (!q.found) return <div key={q.id} className="status-FAIL">✗ {t("quote.notFound")}</div>;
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

/** The quotes an action cites, read from the scenario. Same shape as the backend trace gives. */
export function quotesOf(ir: ScenarioIR, actionId?: string): TraceQuote[] {
  const action = actionId ? ir.actions.find((a) => a.id === actionId) : undefined;
  const byId = new Map((ir.evidence ?? []).map((e) => [e.id, e]));
  return (action?.evidence_refs ?? []).map((id) => {
    const e = byId.get(id);
    if (!e) return { id, found: false };
    return { id, found: true, quote: e.quote, locator: e.locator as TraceQuote["locator"], quote_match: (e as TraceQuote).quote_match, quote_verified: e.quote_verified };
  });
}

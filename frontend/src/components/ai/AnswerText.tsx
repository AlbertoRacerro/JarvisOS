import { splitAnswer, type AnswerSection } from "./chatPresentation";
import JarvisMessageText from "./JarvisMessageText";

const LABELS: Record<AnswerSection["kind"], string> = { numbers: "Numeri", sources: "Fonti", caveats: "Limiti" };

/** The answer in full view; numbers, sources and caveats one click away. */
export default function AnswerText({ text }: Readonly<{ text: string }>) {
  const { lead, sections } = splitAnswer(text);
  return <>
    <JarvisMessageText text={lead} />
    {sections.length ? <div className="jarvis-answer-sections">{sections.map((section, index) =>
      <details key={index} className={`jarvis-answer-section jarvis-answer-section--${section.kind}`}>
        <summary>{LABELS[section.kind]}{section.count === 1 ? "" : ` · ${section.count || "nessuno"}`}</summary>
        <JarvisMessageText text={section.body} />
      </details>)}</div> : null}
  </>;
}

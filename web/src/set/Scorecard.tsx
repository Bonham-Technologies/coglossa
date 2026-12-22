import {
  runScorecardCsvUrl,
  setScorecardCsvUrl,
  useSetScorecard,
  type LanguageScorecard,
  type RunScorecard,
} from "../api/scorecard";
import { ErrorMessage } from "../components/ErrorMessage";
import { Loading } from "../components/Loading";
import { FLAG_STATUS_WORDS, plural } from "../lib/flags";
import { languageName } from "../lib/languages";
import { categoryLabel } from "../review/labels";
import { sameLanguage } from "./languages";

type Figures = LanguageScorecard | RunScorecard;

function oneDecimal(n: number): string {
  return n.toLocaleString(undefined, { maximumFractionDigits: 1 });
}

function errorCount(card: Figures): number {
  return card.minor + card.major + card.critical;
}

/** The penalty in plain words; null when nothing was checked: no figure at all, never 0. */
function penalty(card: Figures): string | null {
  if (card.penalty_total === null) return null;
  if (card.penalty_per_1000_words === null) return `${card.penalty_total}`;
  return `${oneDecimal(card.penalty_per_1000_words)} per 1,000 checked words of the original (${card.penalty_total} in all)`;
}

function Totals({ card }: { card: LanguageScorecard }) {
  const shown = penalty(card);
  return (
    <ul>
      {shown === null ? (
        <li>The checking model didn&apos;t check any passage, so there is no penalty.</li>
      ) : (
        <li>Penalty: {shown}. A minor error counts 1, a major one 5 and a critical one 25.</li>
      )}
      {card.not_checked > 0 ? (
        <li>
          {card.not_checked} of {plural(card.passages, "passage")} not checked by the checking
          model; they are left out of every figure here.
        </li>
      ) : null}
      {card.carried > 0 ? (
        <li>
          {plural(card.carried, "passage")} carried over from an earlier version of a file and not
          checked again; {card.carried === 1 ? "it is" : "they are"} left out of every figure here.
        </li>
      ) : null}
      {card.dismissed > 0 ? (
        <li>
          {plural(card.dismissed, "error")} left out because a reviewer marked{" "}
          {card.dismissed === 1 ? "it" : "them"} “{FLAG_STATUS_WORDS.dismissed}”.
        </li>
      ) : null}
    </ul>
  );
}

function ErrorTable({ card }: { card: LanguageScorecard }) {
  return (
    <table aria-label="Errors by type">
      <thead>
        <tr>
          <th>Type of error</th>
          <th>Minor</th>
          <th>Major</th>
          <th>Critical</th>
        </tr>
      </thead>
      <tbody>
        {card.errors.map((e) => (
          <tr key={e.category}>
            <th scope="row">{categoryLabel(e.category)}</th>
            <td>{e.minor}</td>
            <td>{e.major}</td>
            <td>{e.critical}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function FileTable({ files }: { files: RunScorecard[] }) {
  return (
    <table aria-label="Scorecard by file">
      <thead>
        <tr>
          <th>File</th>
          <th>Errors</th>
          <th>Penalty</th>
          <th>Passages not checked</th>
        </tr>
      </thead>
      <tbody>
        {files.map((f) => (
          <tr key={f.run_id}>
            <th scope="row" dir="auto">
              {f.filename}
            </th>
            <td>{errorCount(f)}</td>
            <td>{penalty(f) ?? "None: not checked"}</td>
            <td>{f.not_checked}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** CGL-149: the quality scorecard of the language shown, under Technical details. */
export function Scorecard({
  projectId,
  lang,
  runId,
}: {
  projectId: string;
  lang: string;
  runId: string | undefined;
}) {
  const scorecard = useSetScorecard(projectId);
  if (scorecard.isPending) return <Loading />;
  if (scorecard.isError) return <ErrorMessage error={scorecard.error} />;
  const card = scorecard.data.languages.find((l) => sameLanguage(l.target_lang, lang));
  return (
    <>
      <p className="muted">
        The errors in the {languageName(lang)} translation, over the latest version of each file.
        They were found by the checking model, not by a human evaluation, in the translation as
        Coglossa made it: a reviewer&apos;s later changes don&apos;t remove them. There is no pass
        mark, and nothing here changes how passages are translated or flagged.
      </p>
      {card && card.passages > 0 ? (
        <>
          <Totals card={card} />
          {card.judged > 0 ? <ErrorTable card={card} /> : null}
          <FileTable files={card.files} />
        </>
      ) : (
        <p>No passages to score yet.</p>
      )}
      <p>
        <a href={setScorecardCsvUrl(projectId, lang)} download>
          Download the scorecard as a spreadsheet (CSV)
        </a>
        {runId !== undefined ? (
          <>
            {" · "}
            <a href={runScorecardCsvUrl(runId)} download>
              Download this file&apos;s scorecard only
            </a>
          </>
        ) : null}
      </p>
    </>
  );
}

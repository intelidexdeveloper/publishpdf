import { Link } from "react-router-dom";
import { type Report } from "../api";
import { reportPath, workspacePath } from "../paths";
import { draftState, hasLiveDraft } from "../reportList";
import { reportName } from "../reportName";
import { useWorkspaceSlug } from "../workspace";

const SHOWN = 6;

/** The drafts of live reports that wait to be published, each with a link straight to its review.
 *  `first`: the ones just made, listed before the others. */
export default function DraftsWaiting({ reports, first = [] }: { reports: Report[]; first?: string[] }) {
  const ws = useWorkspaceSlug();
  const made = (r: Report) => r.latest_version!.created_at;
  const drafts = reports.filter(hasLiveDraft).sort((a, b) =>
    Number(first.includes(b.id)) - Number(first.includes(a.id)) || made(b).localeCompare(made(a)));
  if (!drafts.length) return null;
  return (
    <section className="card drafts-waiting" aria-labelledby="drafts-waiting-h">
      <div className="toolbar" style={{ justifyContent: "space-between" }}>
        <h2 id="drafts-waiting-h">Drafts waiting to be published ({drafts.length})</h2>
        {drafts.length > SHOWN && <Link to={`${workspacePath(ws)}?show=drafts`}>See all {drafts.length} drafts</Link>}
      </div>
      <p className="muted small" style={{ margin: "4px 0 8px" }}>The live pages stay as they are until you publish these.</p>
      <ul className="draft-list">
        {drafts.slice(0, SHOWN).map((r) => {
          const state = draftState(r);
          return (
            <li key={r.id}>
              <span className="draft-name">{reportName(r)}</span>
              <span className={`badge ${state.tone}`}>{state.label}</span>
              <Link className="button secondary small" to={reportPath(ws, r, "review")} aria-label={`Open the draft of ${reportName(r)}`}>Open draft →</Link>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

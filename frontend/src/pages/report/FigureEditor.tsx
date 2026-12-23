import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { post, type Figure, type Report, type VersionDetail } from "../../api";
import PdfCrop from "../../components/PdfCrop";
import { Button } from "../../components/Spinner";
import { decisionsLocked } from "./ValidationTab";

type Save = { action: "edit" | "not_a_figure"; value?: string; apply: boolean };

/** Correct any figure from Review page, flagged or not, beside where it's printed in the PDF.
 *  "Save and update page" puts it on the page at once; "Save, keep editing" leaves it waiting
 *  with the other corrections for one Apply changes. */
export default function FigureEditor({ tenantId, report, version, figure, crop = true }: {
  tenantId: string; report: Report; version: VersionDetail; figure: Figure;
  /** Show the spot in the PDF (off where the page around it is already shown). */
  crop?: boolean;
}) {
  const qc = useQueryClient();
  const base = `/api/tenants/${tenantId}/reports/${report.id}/versions/${version.id}`;
  const [value, setValue] = useState(figure.raw);
  const [saved, setSaved] = useState<"applied" | "waiting" | null>(null);
  useEffect(() => { setValue(figure.raw); }, [figure.id, figure.raw]);
  useEffect(() => { setSaved(null); }, [figure.id]);
  const save = useMutation({
    mutationFn: async ({ apply, ...body }: Save) => {
      await post(`${base}/figures/${encodeURIComponent(figure.id)}`, body);
      if (apply) await post(`${base}/apply-changes`);
    },
    onMutate: () => setSaved(null),
    // (also after an error: the value may be saved even when starting the update failed)
    onSettled: async (_r, err, { apply }) => {
      await Promise.all([["version", version.id], ["schema", version.id], ["issues", version.id], ["report", report.id]]
        .map((queryKey) => qc.invalidateQueries({ queryKey })));
      // (while a build is running, the next one starts by itself with every saved correction)
      if (!err) setSaved(apply || version.status === "processing" ? "applied" : "waiting");
    },
  });
  const locked = decisionsLocked(version);
  const same = value.trim() === figure.raw || !value.trim();
  const page = version.pages.find((p) => p.page === figure.source.page);
  const busy = (what: (s: Save) => boolean) => save.isPending && !!save.variables && what(save.variables);
  return (
    <form className="stack figure-editor" onSubmit={(e) => { e.preventDefault(); if (!same && !locked && !save.isPending) save.mutate({ action: "edit", value: value.trim(), apply: true }); }}>
      <div className={crop && page ? "figure-editor-row" : undefined}>
      {crop && page && <PdfCrop src={`${base}/pages/${page.page}.png?zoom=2`} pageWidth={page.width} pageHeight={page.height}
        bbox={figure.source.bbox} label={`${figure.raw} on page ${page.page} of the PDF`} />}
      <label className="field">
        <span className="label">Value, exactly as printed in the PDF</span>
        <input value={value} onChange={(e) => setValue(e.target.value)} autoFocus />
      </label>
      </div>
      <div className="btn-row">
        <Button className="primary" disabled={same || locked || save.isPending} busy={busy((s) => s.apply)} busyLabel="Saving">Save and update page</Button>
        <Button className="secondary" type="button" disabled={same || locked || save.isPending} busy={busy((s) => s.action === "edit" && !s.apply)} busyLabel="Saving"
          onClick={() => save.mutate({ action: "edit", value: value.trim(), apply: false })}>Save, keep editing</Button>
        {figure.status === "active" && <Button className="link small" type="button" disabled={locked || save.isPending} busy={busy((s) => s.action === "not_a_figure")} busyLabel="Saving"
          onClick={() => save.mutate({ action: "not_a_figure", apply: false })}>Not a figure</Button>}
      </div>
      {save.isError && <p className="error small" role="alert">{save.error.message}</p>}
      {saved && <p className="small ok-text" role="status">{saved === "waiting" ? "Saved. It goes on the page when you apply your changes."
        : version.status === "processing" ? "Saved. The page is being updated and checked." : "Saved. The page is up to date."}</p>}
      {locked && <p className="muted small">The PDF is being read. You can edit when that finishes.</p>}
    </form>
  );
}

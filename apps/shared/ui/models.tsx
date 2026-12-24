import { useQuery } from "@tanstack/react-query";
import { api, data, type Schemas } from "../api-client/index.ts";
import { formatTime } from "../money/index.ts";
import { Facts, Page, Panel, Status, Table, View, words } from "./index.tsx";
import { Act } from "./staff.tsx";

type Model = Schemas["Models"]["items"][number];
const number = (value: unknown, places = 3) => (typeof value === "number" ? value.toFixed(places) : "–");
const percent = (value: unknown) => (typeof value === "number" ? `${(value * 100).toFixed(1)} %` : "–");
const state = (psi: number) => (psi >= 0.25 ? "Changed a lot" : psi >= 0.1 ? "Changed" : "As in training");

/** Models of the Risk Service. Analysts may change which one decides, auditors only look. */
export function Models({ manage }: { manage: boolean }) {
  const query = useQuery({ queryKey: ["models"], refetchInterval: 30000, queryFn: () => data(api.GET("/api/v1/risk/models", {})) });
  const change = (version: string, to: "activate" | "retire") => async (reason: string) => {
    const options = { params: { path: { version } }, body: { reason } };
    await data(to === "activate" ? api.POST("/api/v1/risk/models/{version}/activate", options) : api.POST("/api/v1/risk/models/{version}/retire", options));
    await query.refetch();
  };
  return (
    <Page title="Risk models">
      <p>The rules always apply. An active model can only make a decision stricter. A model in the shadow is on trial: it is measured and decides nothing.</p>
      <View query={query} isEmpty={(d) => !d.items.length} empty="No model is installed. The rules decide alone.">{(d) => <>{d.items.map((m) => <One key={m.version} model={m} actions={manage && (
        <div className="flex flex-wrap gap-2">
          {m.status !== "ACTIVE" && m.gate_passed && <Act name="Activate" title={`Let ${m.version} decide?`} summary="It takes part in every decision from now on. The model that is active now is retired, and can be activated again." run={change(m.version, "activate")} />}
          {m.status !== "RETIRED" && <Act name="Retire" danger title={`Take ${m.version} out of service?`} summary={m.status === "ACTIVE" ? "The rules decide alone until another model is activated." : "The trial ends."} run={change(m.version, "retire")} />}
        </div>)} />)}</>}</View>
    </Page>
  );
}

function One({ model: m, actions }: { model: Model; actions: React.ReactNode }) {
  const q = m.metrics as Record<string, unknown>;
  const review = (q.at_review ?? {}) as Record<string, unknown>;
  return (
    <Panel title={m.version}>
      <Facts items={[
        ["Status", <Status key="s" value={m.status} />], ["Kind", words(m.kind)], ["Since", formatTime(m.deployed_at)],
        ["Evaluation", m.gate_passed ? "Passed" : "Not passed, so it cannot be activated"],
        ["Quality (PR-AUC)", `${number(q.pr_auc)}, the rules alone reach ${number(q.rules_pr_auc)}`],
        ["Fraud found", percent(review.recall)], ["Honest transfers stopped", percent(review.false_positive_rate)],
        ["Trial, last 7 days", `${m.trial_scores_7d} scored, ${m.trial_flagged_7d} would have been stopped`],
      ]} />
      {m.drift.length > 0 && <details className="min-w-0"><summary className="cursor-pointer underline">Compare recent transfers with the training</summary>
        <Table caption="Change since the training (population stability index)" rows={m.drift} id={(r) => r.name} columns={[{ name: "Number", cell: (r) => words(r.name) }, { name: "Index", right: true, cell: (r) => number(r.psi) }, { name: "Meaning", cell: (r) => state(r.psi) }, { name: "Transfers", right: true, cell: (r) => r.samples }, { name: "Measured", cell: (r) => formatTime(r.checked_at) }]} /></details>}
      {actions}
    </Panel>
  );
}

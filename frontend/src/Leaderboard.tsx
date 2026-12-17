import { useEffect, useState } from "react";
import { api, type Leaderboard } from "./api";

const pct = (v: number | null | undefined) => (v == null ? "n/a" : `${(v * 100).toFixed(1)}%`);
const score = (v: number | null | undefined) => (v == null ? "n/a" : v.toFixed(1));

export default function LeaderboardView() {
  const [index, setIndex] = useState<{ configured: boolean; runs: string[] } | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [board, setBoard] = useState<Leaderboard | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    api
      .runs()
      .then((data) => {
        if (!alive) return;
        setIndex(data);
        setSelected((current) => current ?? data.runs[0] ?? null);
      })
      .catch((e: Error) => {
        if (alive) setError(e.message);
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, []);

  useEffect(() => {
    if (!selected) {
      setBoard(null);
      return;
    }
    let alive = true;
    setLoading(true);
    setError(null);
    api
      .run(selected)
      .then((data) => {
        if (alive) setBoard(data);
      })
      .catch((e: Error) => {
        if (alive) setError(e.message);
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [selected]);

  if (index === null && !error) return <p className="muted">Loading leaderboard…</p>;
  if (error && !board) return <div className="banner bad">{error}</div>;
  if (index && !index.configured) {
    return (
      <p className="muted">
        No run directory is configured. Set <code>CODEJUDGE_RUNS_DIR</code> to a folder of benchmark runs.
      </p>
    );
  }
  if (index && index.runs.length === 0) {
    return <p className="muted">No benchmark runs in the configured directory.</p>;
  }

  return (
    <section className="leaderboard">
      <div className="row">
        <label>
          Run
          <select value={selected ?? ""} onChange={(e) => setSelected(e.target.value)}>
            {index?.runs.map((id) => (
              <option key={id} value={id}>
                {id}
              </option>
            ))}
          </select>
        </label>
      </div>
      {loading && <p className="muted">Loading run…</p>}
      {error && <div className="banner bad">{error}</div>}
      {board && (
        <>
          <p className="muted">
            {board.tasks.length} tasks, {board.samples_per_task} samples each. Scores are the ones stored with this
            run.
          </p>
          <div className="table-wrap">
            <table className="mini board">
              <thead>
                <tr>
                  <th>Generator</th>
                  <th>pass@1</th>
                  <th>pass@k</th>
                  <th>Mean score</th>
                  <th>Security failures</th>
                </tr>
              </thead>
              <tbody>
                {board.generators.map((g) => (
                  <tr key={g.generator}>
                    <td>{g.generator}</td>
                    <td>{pct(g.pass_at_1)}</td>
                    <td>
                      {Object.entries(g.pass_at_k)
                        .map(([k, v]) => `@${k} ${pct(v)}`)
                        .join(" · ") || "n/a"}
                    </td>
                    <td>{score(g.mean_score)}</td>
                    <td>{pct(g.security_failure_rate)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <h3>Pairwise gaps</h3>
          {board.pairwise.length === 0 ? (
            <p className="muted">No pair has enough scored tasks to compare.</p>
          ) : (
            <div className="table-wrap">
              <table className="mini board">
                <thead>
                  <tr>
                    <th>A</th>
                    <th>B</th>
                    <th>Score gap</th>
                    <th>P(A better)</th>
                    <th>Significant</th>
                  </tr>
                </thead>
                <tbody>
                  {board.pairwise.map((p) => (
                    <tr key={`${p.a}-${p.b}`}>
                      <td>{p.a}</td>
                      <td>{p.b}</td>
                      <td>
                        {p.score_diff.toFixed(1)} ({p.score_diff_ci[0].toFixed(1)}, {p.score_diff_ci[1].toFixed(1)})
                      </td>
                      <td>{pct(p.prob_a_better)}</td>
                      <td>{p.significant ? "yes" : "no"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <ul className="notes">
            {board.notes.map((n) => (
              <li key={n}>{n}</li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

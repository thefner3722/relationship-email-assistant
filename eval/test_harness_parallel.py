"""--workers: several cases at once must give the same rows as one after another. No API: fake system + fake judge."""
import harness
from test_harness import CASES, fake_layer0, _mock_with_spec

SKIP = {"latency_s", "wall_s"}          # timing differs between runs


def _clean(rows):
    return [{k: v for k, v in r.items() if k not in SKIP} for r in rows]


def test_parallel_matches_sequential(tmp_path, monkeypatch):
    monkeypatch.setattr(harness, "RESULTS", tmp_path)
    kw = dict(draft_fn=fake_layer0, call_fn=_mock_with_spec, judge_runs=3, judge_reference=False, quiet=True)
    seq = harness.run_system("layer0", CASES, "SEQ", **kw)
    par = harness.run_system("layer0", CASES, "PAR", workers=3, **kw)
    assert [r["id"] for r in par] == [r["id"] for r in seq]            # same cases, in case order
    assert _clean(par) == _clean(seq)                                  # same results, error rows included
    assert len((tmp_path / "PAR_layer0_rows.jsonl").read_text().splitlines()) == len(CASES)

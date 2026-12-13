"""Read-only retrieval tools. Every query is cut off at the request's as_of date."""
import csv, sqlite3, functools
from pathlib import Path

class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.db = {}
        for name in ("case_scopes", "delivery_report", "outcome_reports", "secondary_reports",
                     "ad_limits", "ads", "ab_tests", "video_segment_metrics"):
            con = sqlite3.connect(f"file:{self.root / (name + '.sqlite')}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            self.db[name] = con

    def rows(self, db, sql, args=()):
        return [dict(r) for r in self.db[db].execute(sql, args)]

    def requests(self, name="marketing_requests.csv"):
        with open(self.root / name, encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def brief(self, campaign_id):
        for p in sorted((self.root / "campaign_briefs").glob("*.md")):
            text = p.read_text(encoding="utf-8")
            if f"`{campaign_id}`" in text:
                return text
        return ""

    def scopes(self, case_id):
        return self.rows("case_scopes", "select * from case_scopes where case_id=? order by scope_id", (case_id,))

    def deliveries(self, scope_id, as_of):
        return self.rows("delivery_report", "select * from delivery_report where scope_id=? and delivery_date<=? "
                         "order by delivery_id", (scope_id, as_of))

    def outcome(self, delivery_id, event, as_of):
        r = self.rows("outcome_reports", "select * from outcome_reports where delivery_id=? and event=? and "
                      "reported_on<=? order by reported_on desc limit 1", (delivery_id, event, as_of))
        return r[0] if r else None

    def secondary(self, delivery_id, metric, as_of):
        r = self.rows("secondary_reports", "select * from secondary_reports where delivery_id=? and metric=? and "
                      "reported_on<=? order by reported_on desc limit 1", (delivery_id, metric, as_of))
        return r[0] if r else None

    def limits(self, scope_id, ad_id, as_of):
        return self.rows("ad_limits", "select * from ad_limits where scope_id=? and ad_id=? and reported_on<=? "
                         "order by reported_on, limit_id", (scope_id, ad_id, as_of))

    def ad(self, ad_id):
        r = self.rows("ads", "select * from ads where ad_id=?", (ad_id,))
        return r[0] if r else {}

    def comparisons(self, delivery_ids, as_of):
        ids = set()
        for d in delivery_ids:
            ids |= {r["comparison_id"] for r in self.rows(
                "ab_tests", "select comparison_id from ab_tests where delivery_id=? and reported_on<=?", (d, as_of))}
        return {c: self.rows("ab_tests", "select * from ab_tests where comparison_id=? and reported_on<=? "
                             "order by arm_id, delivery_id", (c, as_of)) for c in sorted(ids)}

    def segments(self, delivery_id, as_of):
        return self.rows("video_segment_metrics", "select * from video_segment_metrics where delivery_id=? and "
                         "reported_on<=? order by segment_start_ms", (delivery_id, as_of))

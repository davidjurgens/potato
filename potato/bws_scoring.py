"""
Best-Worst Scaling Score Estimation

Computes item scores from BWS annotations using three methods:
1. Counting: score = (best_count - worst_count) / appearances  (no dependencies)
2. Bradley-Terry: pairwise comparison model via choix  (requires choix)
3. Plackett-Luce: partial ranking model via choix  (requires choix)

Usage as library:
    from potato.bws_scoring import BwsScorer
    scorer = BwsScorer(annotations, pool_items, id_key)
    scores = scorer.counting()

Usage as CLI:
    python -m potato.bws_scoring --config config.yaml --method counting
"""

import argparse
import csv
import logging
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


class BwsScorer:
    """Compute BWS scores from annotations."""

    def __init__(
        self,
        annotations: List[Dict[str, Any]],
        pool_items: List[Dict[str, Any]],
        id_key: str,
        text_key: str = "text",
    ):
        """
        Args:
            annotations: List of annotation dicts, each with:
                - "instance_id": tuple instance ID (e.g. "bws_tuple_0001")
                - "bws_items": list of {source_id, text, position}
                - "best": position label (e.g. "B")
                - "worst": position label (e.g. "D")
                - "annotator": username
            pool_items: Original pool items
            id_key: Key for item IDs in pool_items
            text_key: Key for item text in pool_items
        """
        self.annotations = annotations
        self.pool_items = pool_items
        self.id_key = id_key
        self.text_key = text_key

        # Build item index
        self.item_ids = [str(item[id_key]) for item in pool_items]
        self.item_texts = {
            str(item[id_key]): str(item.get(text_key, ""))
            for item in pool_items
        }
        self.item_id_to_idx = {iid: idx for idx, iid in enumerate(self.item_ids)}

    def _resolve_annotation(
        self, ann: Dict[str, Any]
    ) -> Optional[Tuple[str, str, List[str]]]:
        """Resolve an annotation to (best_source_id, worst_source_id, all_source_ids).

        Returns None if annotation is incomplete.
        """
        best_pos = ann.get("best")
        worst_pos = ann.get("worst")
        bws_items = ann.get("bws_items", [])

        if not best_pos or not worst_pos or not bws_items:
            return None

        pos_to_id = {item["position"]: item["source_id"] for item in bws_items}
        best_id = pos_to_id.get(best_pos)
        worst_id = pos_to_id.get(worst_pos)

        if not best_id or not worst_id:
            return None

        all_ids = [item["source_id"] for item in bws_items]
        return best_id, worst_id, all_ids

    def counting(self) -> Dict[str, Dict[str, Any]]:
        """Counting method: score = (best_count - worst_count) / appearances.

        Returns dict mapping item_id to {score, best_count, worst_count, appearances, text}.
        """
        best_counts = {iid: 0 for iid in self.item_ids}
        worst_counts = {iid: 0 for iid in self.item_ids}
        appearances = {iid: 0 for iid in self.item_ids}

        for ann in self.annotations:
            resolved = self._resolve_annotation(ann)
            if not resolved:
                continue

            best_id, worst_id, all_ids = resolved
            for iid in all_ids:
                if iid in appearances:
                    appearances[iid] += 1
            if best_id in best_counts:
                best_counts[best_id] += 1
            if worst_id in worst_counts:
                worst_counts[worst_id] += 1

        scores = {}
        for iid in self.item_ids:
            app = appearances[iid]
            if app > 0:
                score = (best_counts[iid] - worst_counts[iid]) / app
            else:
                score = 0.0

            scores[iid] = {
                "score": score,
                "best_count": best_counts[iid],
                "worst_count": worst_counts[iid],
                "appearances": app,
                "text": self.item_texts.get(iid, ""),
            }

        return scores

    def bradley_terry(self) -> Dict[str, Dict[str, Any]]:
        """Bradley-Terry model via choix.

        Converts each BWS annotation to pairwise comparisons:
        - Best item beats every other item (K-1 comparisons)
        - Every item other than best beats the worst item (K-2 comparisons)
        """
        try:
            import choix
        except ImportError:
            raise ImportError(
                "Bradley-Terry scoring requires the 'choix' package. "
                "Install it with: pip install choix"
            )

        n_items = len(self.item_ids)
        comparisons = []

        for ann in self.annotations:
            resolved = self._resolve_annotation(ann)
            if not resolved:
                continue

            best_id, worst_id, all_ids = resolved
            best_idx = self.item_id_to_idx.get(best_id)
            worst_idx = self.item_id_to_idx.get(worst_id)

            if best_idx is None or worst_idx is None:
                continue

            # Best beats all others
            for iid in all_ids:
                idx = self.item_id_to_idx.get(iid)
                if idx is not None and idx != best_idx:
                    comparisons.append((best_idx, idx))

            # All others beat worst. Best over worst is already counted
            # above; adding it again weighted it double, so a judgment over
            # k items gives 2k - 3 pairs, not 2k - 2.
            for iid in all_ids:
                idx = self.item_id_to_idx.get(iid)
                if idx is not None and idx not in (worst_idx, best_idx):
                    comparisons.append((idx, worst_idx))

        if not comparisons:
            return {
                iid: {"score": 0.0, "text": self.item_texts.get(iid, "")}
                for iid in self.item_ids
            }

        params = choix.ilsr_pairwise(n_items, comparisons, alpha=0.01)

        scores = {}
        for iid in self.item_ids:
            idx = self.item_id_to_idx[iid]
            scores[iid] = {
                "score": float(params[idx]),
                "text": self.item_texts.get(iid, ""),
            }

        return scores

    def plackett_luce(self) -> Dict[str, Dict[str, Any]]:
        """Best-worst Plackett-Luce (MaxDiff) model, fitted by maximum likelihood.

        Each judgment over a tuple S is two Plackett-Luce choices: best is
        drawn from S with probability softmax(u) and worst from the rest with
        probability softmax(-u). Scores are the fitted utilities u, on a log
        scale like Bradley-Terry's, with a small L2 penalty (0.01) so items
        that always win or always lose stay finite.

        This used to build the same 2k-3 pairwise comparisons as
        ``bradley_terry`` and fit them with the same routine, so the two
        methods returned identical numbers. Needs scipy, not choix.
        """
        import numpy as np
        from scipy.optimize import minimize
        from scipy.special import logsumexp

        n_items = len(self.item_ids)
        judgments = []
        for ann in self.annotations:
            resolved = self._resolve_annotation(ann)
            if not resolved:
                continue
            best_id, worst_id, all_ids = resolved
            members = [self.item_id_to_idx.get(iid) for iid in all_ids]
            members = [m for m in dict.fromkeys(members) if m is not None]
            best = self.item_id_to_idx.get(best_id)
            worst = self.item_id_to_idx.get(worst_id)
            if best is None or worst is None or best == worst:
                continue
            if best not in members or worst not in members or len(members) < 2:
                continue
            rest = [m for m in members if m != best]
            judgments.append((np.array(members), best, np.array(rest), worst))

        if not judgments:
            return {
                iid: {"score": 0.0, "text": self.item_texts.get(iid, "")}
                for iid in self.item_ids
            }

        penalty = 0.01

        def objective(u):
            nll = penalty * float(u @ u)
            grad = 2 * penalty * u
            for members, best, rest, worst in judgments:
                # best ~ softmax(u) over the tuple
                p = np.exp(u[members] - logsumexp(u[members]))
                nll -= u[best] - logsumexp(u[members])
                grad[members] += p
                grad[best] -= 1.0
                # worst ~ softmax(-u) over the tuple minus best
                q = np.exp(-u[rest] - logsumexp(-u[rest]))
                nll -= -u[worst] - logsumexp(-u[rest])
                grad[rest] -= q
                grad[worst] += 1.0
            return nll, grad

        result = minimize(objective, np.zeros(n_items), jac=True,
                          method="L-BFGS-B")
        params = result.x - result.x.mean()

        scores = {}
        for iid in self.item_ids:
            idx = self.item_id_to_idx[iid]
            scores[iid] = {
                "score": float(params[idx]),
                "text": self.item_texts.get(iid, ""),
            }

        return scores

    def score(self, method: str = "counting") -> Dict[str, Dict[str, Any]]:
        """Compute scores using the specified method."""
        if method == "counting":
            return self.counting()
        elif method == "bradley_terry":
            return self.bradley_terry()
        elif method == "plackett_luce":
            return self.plackett_luce()
        else:
            raise ValueError(
                f"Unknown scoring method: {method}. "
                "Use 'counting', 'bradley_terry', or 'plackett_luce'."
            )


def write_scores(
    scores: Dict[str, Dict[str, Any]],
    output_path: str,
) -> None:
    """Write scores to a TSV file.

    Output columns: item_id, text, score, best_count, worst_count, appearances, rank
    """
    # Sort by score descending
    sorted_items = sorted(scores.items(), key=lambda x: x[1]["score"], reverse=True)

    os.makedirs(os.path.dirname(output_path) if os.path.dirname(output_path) else ".", exist_ok=True)

    from potato.export.csv_safety import spreadsheet_safe

    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, delimiter="\t")
        writer.writerow(
            ["item_id", "text", "score", "best_count", "worst_count", "appearances", "rank"]
        )
        for rank, (item_id, data) in enumerate(sorted_items, 1):
            writer.writerow([
                spreadsheet_safe(item_id),
                spreadsheet_safe(data.get("text", "")),
                f"{data['score']:.6f}",
                data.get("best_count", ""),
                data.get("worst_count", ""),
                data.get("appearances", ""),
                rank,
            ])

    logger.info(f"Wrote BWS scores to {output_path}")


def annotations_from_records(records: List[Dict[str, Any]], bws_schema_name: str,
                             tuples_by_id: Dict[str, List[Dict[str, Any]]]
                             ) -> List[Dict[str, Any]]:
    """BWS annotation records from the export loader's per-annotator records.

    ``records`` is what ``potato.export.cli.load_annotations_from_output_dir``
    reads from each annotator's ``user_state.json``; ``tuples_by_id`` maps an
    instance id to its tuple (``[{source_id, text, position}]``).
    """
    out = []
    for record in records:
        answer = (record.get("labels") or {}).get(bws_schema_name) or {}
        best, worst = answer.get("best"), answer.get("worst")
        bws_items = tuples_by_id.get(str(record.get("instance_id")), [])
        if not best or not worst or not bws_items:
            continue
        out.append({
            "instance_id": record.get("instance_id"),
            "bws_items": bws_items,
            "best": best,
            "worst": worst,
            "annotator": record.get("user_id"),
        })
    return out


def main():
    """CLI entry point for BWS scoring."""
    parser = argparse.ArgumentParser(
        description="Compute BWS scores from Potato annotation output"
    )
    parser.add_argument(
        "--config", required=True, help="Path to Potato config YAML file"
    )
    parser.add_argument(
        "--method",
        default="counting",
        choices=["counting", "bradley_terry", "plackett_luce"],
        help="Scoring method (default: counting)",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Output TSV file path (default: {output_dir}/bws_scores.tsv)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)

    # The export CLI's loader: paths resolved against the config's folder,
    # and each annotator's user_state.json read the way the server writes it.
    # This used to read {output_dir}/{annotator}.jsonl, which Potato does not
    # write, so it never found an annotation.
    from potato.export.cli import build_export_context
    from potato.server_utils.bws_options import bws_items_of, options_scheme
    from potato.server_utils.bws_options import pool_items as options_pool

    context = build_export_context(args.config)
    config = context.config
    output_dir = context.output_dir
    id_key = config["item_properties"]["id_key"]
    text_key = config["item_properties"]["text_key"]

    bws_schema_name = next((scheme["name"] for scheme in config.get("annotation_schemes", [])
                            if scheme.get("annotation_type") == "bws"), None)
    if not bws_schema_name:
        print("Error: No BWS annotation scheme found in config", file=sys.stderr)
        sys.exit(1)

    data_items = [item for item in context.items.values() if isinstance(item, dict)]
    bws_config = config.get("bws_config")
    if bws_config:
        # The server replaces the pool with tuples generated from a seed at
        # boot; the same generator over the same items gives the same tuples.
        from potato.bws_tuple_generator import BwsTupleGenerator

        pool_items = [dict(item) for item in data_items]
        tuples = BwsTupleGenerator(
            pool_items=[dict(item) for item in data_items],
            id_key=id_key,
            text_key=text_key,
            tuple_size=bws_config.get("tuple_size", 4),
            num_tuples=bws_config.get("num_tuples"),
            seed=bws_config.get("seed", 42),
            min_item_appearances=bws_config.get("min_item_appearances"),
        ).generate()
        tuples_by_id = {str(t[id_key]): t["_bws_items"] for t in tuples}
    elif options_scheme(config) is not None:
        # A bws scheme with options_field: each item carries its own options.
        tuples_by_id = {str(item.get(id_key)): bws_items_of(item, config)
                        for item in data_items}
        pool_items = options_pool(data_items, config)
    elif config.get("ibws_config"):
        # Iterative BWS builds each round's tuples from the previous round's
        # answers while the study runs, so they cannot be rebuilt from files.
        print("Error: iterative BWS (ibws_config) generates its rounds while the "
              "study runs. Read its ranking from the running server: "
              "GET /admin/api/ibws_ranking with the admin API key.",
              file=sys.stderr)
        sys.exit(1)
    else:
        print("Error: the bws scheme needs bws_config or options_field",
              file=sys.stderr)
        sys.exit(1)

    annotations = annotations_from_records(context.annotations, bws_schema_name,
                                           tuples_by_id)
    if not annotations:
        print(f"No BWS annotations found in {output_dir}", file=sys.stderr)
        sys.exit(1)

    print(f"Found {len(annotations)} BWS annotations for {len(pool_items)} pool items")

    # Score
    scorer = BwsScorer(annotations, pool_items, id_key, text_key)
    scores = scorer.score(args.method)

    # Write output
    output_path = args.output or os.path.join(output_dir, "bws_scores.tsv")
    write_scores(scores, output_path)
    print(f"Scores written to {output_path}")


if __name__ == "__main__":
    main()

"""测试离线成本测算与 CSV 严格表头/数值校验。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ai_client_switch.cost import analyze_usage_csv, estimate_for_models


class CostTestCase(unittest.TestCase):
    def test_estimate_for_models(self) -> None:
        estimates = estimate_for_models(["deepseek-v4-flash", "qwen3.7-flash"], 1_000_000, 500_000)
        self.assertEqual(estimates[0].model, "qwen3.7-flash")
        self.assertAlmostEqual(estimates[0].estimated_cost or 0.0, 0.21 + 0.425, places=5)

        with self.assertRaises(ValueError):
            estimate_for_models(["deepseek-v4-flash"], -1, 100)

    def test_analyze_usage_csv_valid_and_invalid(self) -> None:
        csv_content = (
            "model,prompt_tokens,completion_tokens\n"
            "deepseek-v4-pro,500000,100000\n"
            "deepseek-v4-pro,500000,100000\n"
            "qwen3.7-plus,200000,50000\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "usage.csv"
            p.write_text(csv_content, encoding="utf-8")
            summary = analyze_usage_csv(p, simulate_models=["qwen3.7-flash", "deepseek-v4-flash"])
            self.assertEqual(summary.total_rows, 3)
            self.assertEqual(summary.total_input_tokens, 1_200_000)
            self.assertEqual(summary.total_output_tokens, 250_000)

            # 缺失必需列必须报错
            bad_header = Path(tmp) / "bad_header.csv"
            bad_header.write_text("model,wrong_col,completion_tokens\nm1,10,20\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                analyze_usage_csv(bad_header)

            # 小数 / Infinity / 负数必须报错
            for bad_val in ("12.5", "Infinity", "-5", "abc"):
                bad_num = Path(tmp) / "bad_num.csv"
                bad_num.write_text(
                    f"model,prompt_tokens,completion_tokens\nm1,{bad_val},20\n",
                    encoding="utf-8",
                )
                with self.assertRaises(ValueError, msg=f"应拒绝非法 token 值: {bad_val}"):
                    analyze_usage_csv(bad_num)


if __name__ == "__main__":
    unittest.main()

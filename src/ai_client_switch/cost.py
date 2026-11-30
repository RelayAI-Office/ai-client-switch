"""本地离线成本估算与用量 CSV 跨模型参考费用分析（严格校验表头与非负整数）。"""

from __future__ import annotations

import csv
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from .presets import MODEL_CATALOG, get_model_spec

_MODEL_COLS = ("model", "model_id", "model_name")
_INPUT_COLS = ("prompt_tokens", "input_tokens", "billed_input_tokens")
_OUTPUT_COLS = ("completion_tokens", "output_tokens", "billed_output_tokens")


@dataclass
class CostEstimate:
    """单个模型的参考成本测算结果（按 model ID 对应内置参考价，不替代实际账单）。"""

    model: str
    input_tokens: int
    output_tokens: int
    input_price_per_m: Optional[float]
    output_price_per_m: Optional[float]
    estimated_cost: Optional[float]
    currency: str


@dataclass
class UsageSummary:
    """CSV 用量账单汇总与替代模型模拟参考成本。"""

    total_rows: int
    total_input_tokens: int
    total_output_tokens: int
    by_model: Dict[str, Dict[str, object]]
    simulated_alternatives: List[Dict[str, object]]


def estimate_for_models(
    models: Sequence[str],
    input_tokens: int,
    output_tokens: int,
) -> List[CostEstimate]:
    """估算相同 Token 量下多个模型的参考费用，并按币种与费用排序。"""
    if type(input_tokens) is not int or type(output_tokens) is not int or input_tokens < 0 or output_tokens < 0:
        raise ValueError("input_tokens 和 output_tokens 必须为非负整数")

    estimates: List[CostEstimate] = []
    seen = set()
    for raw_id in models:
        model_id = raw_id.strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        spec = get_model_spec(model_id)
        if spec.input_price_per_m is not None and spec.output_price_per_m is not None:
            cost = round(
                (input_tokens / 1_000_000 * spec.input_price_per_m)
                + (output_tokens / 1_000_000 * spec.output_price_per_m),
                6,
            )
        else:
            cost = None
        estimates.append(
            CostEstimate(
                model=spec.id,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                input_price_per_m=spec.input_price_per_m,
                output_price_per_m=spec.output_price_per_m,
                estimated_cost=cost,
                currency=spec.currency,
            )
        )
    estimates.sort(key=lambda e: (e.currency, e.estimated_cost if e.estimated_cost is not None else float("inf")))
    return estimates


def _parse_non_negative_int(raw_value: str, row_num: int, col_name: str) -> int:
    text = raw_value.strip()
    if text == "":
        raise ValueError(f"CSV 第 {row_num} 行的列 '{col_name}' 不能为空")
    try:
        value = int(text, 10)
    except ValueError as exc:
        raise ValueError(
            f"CSV 第 {row_num} 行的列 '{col_name}' 值 {raw_value!r} 不是合法十进制整数"
        ) from exc
    if value < 0:
        raise ValueError(f"CSV 第 {row_num} 行的列 '{col_name}' 不能为负数：{value}")
    return value


def _find_column(headers: Sequence[str], candidates: Sequence[str]) -> Optional[str]:
    for c in candidates:
        if c in headers:
            return c
    return None


def analyze_usage_csv(
    csv_path: Path,
    simulate_models: Optional[Sequence[str]] = None,
) -> UsageSummary:
    """严格解析通用 LLM 用量导出 CSV（校验必需列名、重复表头、多余单元格与合法整数）。"""
    if not csv_path.exists():
        raise FileNotFoundError(f"未找到用量 CSV 文件：{csv_path}")

    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        try:
            reader = csv.reader(f, strict=True)
            rows_iter = list(reader)
        except csv.Error as exc:
            raise ValueError(f"CSV 语法格式非法（例如引号未闭合）：{exc}") from exc

    if not rows_iter:
        raise ValueError(f"CSV 文件为空：{csv_path}")

    raw_headers = rows_iter[0]
    data_rows = rows_iter[1:]

    headers = [h.strip().lower() for h in raw_headers]
    if len(headers) != len(set(headers)):
        raise ValueError(f"CSV 存在重复表头列：{headers}")

    model_col = _find_column(headers, _MODEL_COLS)
    in_col = _find_column(headers, _INPUT_COLS)
    out_col = _find_column(headers, _OUTPUT_COLS)
    if not model_col or not in_col or not out_col:
        raise ValueError(
            f"CSV 缺少必需列。需要模型列（{'/'.join(_MODEL_COLS)}）、"
            f"输入 Token 列（{'/'.join(_INPUT_COLS)}）与输出 Token 列（{'/'.join(_OUTPUT_COLS)}）；"
            f"当前表头：{headers}"
        )

    idx_model = headers.index(model_col)
    idx_in = headers.index(in_col)
    idx_out = headers.index(out_col)

    total_rows = 0
    total_in = 0
    total_out = 0
    grouped: Dict[str, Dict[str, int]] = {}

    for row_num, cells in enumerate(data_rows, start=2):
        if not any(c.strip() for c in cells):
            continue
        if len(cells) != len(headers):
            raise ValueError(
                f"CSV 第 {row_num} 行列数不匹配：期望 {len(headers)} 列，实际 {len(cells)} 列"
            )
        model = cells[idx_model].strip()
        if not model:
            raise ValueError(f"CSV 第 {row_num} 行的模型列 '{model_col}' 为空")
        in_tok = _parse_non_negative_int(cells[idx_in], row_num, in_col)
        out_tok = _parse_non_negative_int(cells[idx_out], row_num, out_col)

        total_rows += 1
        total_in += in_tok
        total_out += out_tok
        bucket = grouped.setdefault(model, {"requests": 0, "input_tokens": 0, "output_tokens": 0})
        bucket["requests"] += 1
        bucket["input_tokens"] += in_tok
        bucket["output_tokens"] += out_tok

    by_model: Dict[str, Dict[str, object]] = {}
    for model_id, stats in sorted(grouped.items()):
        est = estimate_for_models([model_id], stats["input_tokens"], stats["output_tokens"])[0]
        by_model[model_id] = {
            **stats,
            "estimated_cost": est.estimated_cost,
            "currency": est.currency,
        }

    alt_ids = list(simulate_models) if simulate_models else [
        "qwen3.7-flash",
        "deepseek-v4-flash",
        "qwen3.7-plus",
        "deepseek-v4-pro",
    ]
    alt_estimates = [asdict(e) for e in estimate_for_models(alt_ids, total_in, total_out)]

    return UsageSummary(
        total_rows=total_rows,
        total_input_tokens=total_in,
        total_output_tokens=total_out,
        by_model=by_model,
        simulated_alternatives=alt_estimates,
    )


def list_priced_models() -> List[str]:
    """返回内置了参考定价的模型 ID 列表。"""
    return sorted(
        m.id for m in MODEL_CATALOG.values()
        if m.input_price_per_m is not None and m.output_price_per_m is not None
    )

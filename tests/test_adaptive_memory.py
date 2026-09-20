from pathlib import Path

import pandas as pd

from mystery_quant.utils.adaptive_memory import (
    AdaptiveChunkConfig,
    AdaptiveChunkSizer,
    iter_csv_chunks,
)


def test_chunk_sizer_expands_with_free_memory_and_tightens_when_memory_is_low() -> None:
    config = AdaptiveChunkConfig(
        reserve_bytes=100,
        target_fraction=0.5,
        min_target_bytes=10,
        max_target_bytes=500,
        min_units=1,
        max_units=100,
        initial_units=1,
    )
    sizer = AdaptiveChunkSizer(config, initial_bytes_per_unit=10)
    sizer.observe(10, 1)

    large = sizer.next_units(available_bytes=1_100)
    small = sizer.next_units(available_bytes=120)

    assert large > small
    assert 1 <= small <= large <= 100


def test_csv_reader_returns_all_rows_with_adaptive_chunks(
    tmp_path: Path,
    monkeypatch,
) -> None:
    path = tmp_path / "rows.csv"
    expected = pd.DataFrame({"signal_date": range(25), "value": range(25, 50)})
    expected.to_csv(path, index=False)
    available = iter((10_000, 1_000, 10_000, 1_000, 10_000))
    monkeypatch.setattr(
        "mystery_quant.utils.adaptive_memory.available_memory_bytes",
        lambda: next(available, 10_000),
    )
    config = AdaptiveChunkConfig(
        reserve_bytes=0,
        target_fraction=0.5,
        min_target_bytes=256,
        max_target_bytes=2_048,
        min_units=1,
        max_units=20,
        initial_units=20,
    )

    chunks = list(iter_csv_chunks(path, config=config))
    actual = pd.concat(chunks, ignore_index=True)

    pd.testing.assert_frame_equal(actual, expected)
    assert len(chunks) > 1

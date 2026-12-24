"""Measured, reproducible synthetic sales workload; never opens a real project."""

import argparse
import csv
import ctypes
import json
import platform
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from dataflow.engine.dataset import load_dataset
from dataflow.engine.demo import sales_steps
from dataflow.engine.pipeline import run_pipeline
from dataflow.engine.readers import ReadOptions, fingerprint
from dataflow.engine.runner import execute
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.metadata import ProjectStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.sources import SourceStore


def peak_working_set_mib():
    if sys.platform != "win32":
        return None

    class ProcessMemoryCounters(ctypes.Structure):
        _fields_ = [
            ("size", ctypes.c_uint32),
            ("page_faults", ctypes.c_uint32),
            ("peak_working_set", ctypes.c_size_t),
            ("other_counters", ctypes.c_size_t * 7),
        ]

    counters = ProcessMemoryCounters()
    counters.size = ctypes.sizeof(counters)
    ctypes.windll.kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    read_memory = ctypes.windll.psapi.GetProcessMemoryInfo
    read_memory.argtypes = (
        ctypes.c_void_p, ctypes.POINTER(ProcessMemoryCounters), ctypes.c_uint32
    )
    if read_memory(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.size):
        return round(counters.peak_working_set / (1024 ** 2), 1)
    return None


def benchmark(blocks, extra_columns=0):
    with TemporaryDirectory(prefix="dataflow-benchmark-") as folder:
        root = Path(folder)
        path = root / "sales.csv"
        sample = Path(__file__).resolve().parents[1] / "samples" / "sales.csv"
        with sample.open(encoding="utf-8-sig", newline="") as file:
            template = list(csv.reader(file))
        with path.open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.writer(file)
            writer.writerow([*template[0], *(f"Extra {n + 1}" for n in range(extra_columns))])
            for i in range(blocks):
                extras = tuple(f"block-{i}-value-{n}" for n in range(extra_columns))
                writer.writerows((f"{i}-{row[0]}", *row[1:], *extras) for row in template[1:])
        start = perf_counter()
        dataset = load_dataset(path)
        read = perf_counter() - start
        start = perf_counter()
        result = run_pipeline(dataset, sales_steps())
        engine = perf_counter() - start
        expected = (6 * blocks, 4 * blocks, 2 * blocks, 430000 * blocks)
        assert (
            result.input_count,
            result.accepted_count,
            result.excluded_count,
            sum(r.values[-1] for r in result.clean.rows),
        ) == expected
        catalog = ProjectStore(root / "catalog.sqlite")
        project = catalog.create_project("Benchmark", "", root / "projects")
        source = SourceStore(project).save(path, ReadOptions(), fingerprint(path), dataset.columns)
        version = PipelineStore(project).save("Sales", source.source_id, sales_steps())
        start = perf_counter()
        run = execute(project, version.version_id)
        persisted = perf_counter() - start
        assert run.status == "completed", run.error
        store = AnalyticsStore(project)
        dashboard_start = perf_counter()
        matched, skipped, revenue, _ = store.summarize(
            run, group="Product", measure="Revenue paise", operation="sum",
            filter_column=None, filter_value=None,
        )
        dashboard = perf_counter() - dashboard_start
        assert (matched, skipped, revenue) == (expected[1], 0, expected[3])
        assert (
            run.input_count,
            run.accepted,
            run.excluded,
            sum(r[-1] for r in store.clean(run.run_id)),
        ) == expected
        publication_run = store.start(version, source)
        start = perf_counter()
        store.complete(publication_run, result)
        publication = perf_counter() - start
        return {
            "input_rows": expected[0],
            "input_columns": len(dataset.columns),
            "accepted": expected[1],
            "excluded": expected[2],
            "revenue_paise": expected[3],
            "read_seconds": round(read, 4),
            "engine_seconds": round(engine, 4),
            "end_to_end_seconds": round(persisted, 4),
            "snapshot_publication_seconds": round(publication, 4),
            "dashboard_sum_seconds": round(dashboard, 4),
            "process_peak_working_set_mib": peak_working_set_mib(),
            "rows_per_second": round(expected[0] / persisted, 1),
            "verified": True,
        }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--blocks", nargs="+", type=int, default=[100, 1000, 5000])
    parser.add_argument("--extra-columns", type=int, default=0)
    parser.add_argument("--output", type=Path, default=Path("benchmarks/results.json"))
    args = parser.parse_args()
    if not all(1 <= n <= 100000 for n in args.blocks):
        parser.error("blocks must be between 1 and 100000")
    if not 0 <= args.extra_columns <= 100:
        parser.error("extra columns must be between 0 and 100")
    result = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "workload": "Unique groups of six sample sales rows; exact duplicate and negative quantity per block",
        "results": [],
    }
    for n in args.blocks:
        row = benchmark(n, args.extra_columns)
        result["results"].append(row)
        print(json.dumps(row), flush=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Summarize exported observation/AP JSONL without changing acquisition rates."""
import argparse
import json
import math
from pathlib import Path
from statistics import median


def number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def summarize(rows):
    groups = {}
    for row in rows:
        groups.setdefault((str(row['aircraft_id']), str(row['stream'])), []).append(row)
    results = []
    for (aircraft, stream), samples in sorted(groups.items()):
        clocks = {}
        for field in ('source_ms', 'gcs_received_ms', 'browser_received_ms', 'ap_ms'):
            times = [n for row in samples if (n := number(row.get(field))) is not None]
            intervals = [b - a for a, b in zip(times, times[1:]) if b > a]
            clocks[field] = {'count': len(times), 'typical_interval_ms': median(intervals) if intervals else None,
                'longest_gap_ms': max(intervals) if intervals else None,
                'duplicates': sum(b == a for a, b in zip(times, times[1:])),
                'out_of_order': sum(b < a for a, b in zip(times, times[1:]))}
        counters = {}
        for field in ('retries', 'failed', 'disconnects', 'rx_bytes', 'tx_bytes'):
            values = [n for row in samples if (n := number(row.get('ap_counters', {}).get(field))) is not None]
            resets = sum(b < a for a, b in zip(values, values[1:]))
            counters[field] = {'status': 'observed' if len(values) >= 2 else 'unsupported or insufficient coverage',
                'samples': len(values), 'resets': resets,
                'delta': sum(b - a for a, b in zip(values, values[1:]) if b >= a) if len(values) >= 2 else None}
        results.append({'aircraft_id': aircraft, 'stream': stream, 'clocks': clocks, 'ap_counters': counters,
            'clock_bases': list(dict.fromkeys(str(row.get('clock_basis', 'unknown')) for row in samples)),
            'overlapping_downloads': sorted({str(item) for row in samples for item in row.get('downloads', [])}),
            'one_way_delay': 'unknown; clocks and transport path are not independently calibrated'})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('jsonl', type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize([json.loads(line) for line in args.jsonl.read_text().splitlines() if line.strip()]), indent=2))


if __name__ == '__main__':
    main()

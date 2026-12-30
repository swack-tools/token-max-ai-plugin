"""Replay context growth from local numeric observations. No configuration changes."""
import json
import statistics
import sys


def replay(rows, limit):
    if not rows or not rows[0][0]:
        raise ValueError("Start with a measured first request after a reset.")
    retained = int(statistics.median(n for first, n, _ in rows if first))
    if retained >= limit:
        raise ValueError("No remaining context at this limit.")
    current = rows[0][1]
    previous = current
    resets = growth = 0
    peak = current
    for first, context, output in rows:
        if type(first) is not bool or type(context) is not int or type(output) is not int or context <= 0 or output < 0:
            raise ValueError("Invalid context observation.")
        step = output + (0 if first else max(0, context - previous))
        growth += step
        current += step
        previous = context + output
        peak = max(peak, current)
        if current >= limit:
            resets += 1
            current = retained
    return dict(requests=len(rows), growth=growth, retained=retained, peak=peak, resets=resets)


if __name__ == "__main__":
    for rows in json.load(sys.stdin):
        results = {n: replay(rows, n) for n in (120000, 160000, 180000, 200000)}
        assert len({v["growth"] for v in results.values()}) == 1
        print(json.dumps(results))

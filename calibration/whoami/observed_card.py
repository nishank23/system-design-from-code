"""Render the frozen forecast with the outcomes of its two registered load grids."""
from statistics import median
import sys

from score import HERE, arm, load

sys.path.insert(0, str(HERE.parents[1] / "system-design-from-code/scripts"))
from decision_card import render


def main():
    doc = load(HERE / "low-load-forecast/decision.json")
    target = load(HERE / "low-load-forecast/capacity.json")["target"]["load"]
    primary = load(HERE / "evidence/scores.json")
    before, after = (arm(HERE / "evidence" / name) for name in ("fine-baseline", "fine-doubled"))
    if not all(result["reliable"] for result in (before, after, primary["baseline"], primary["doubled"])):
        raise ValueError("paired breakpoints require reliable results in both arms")
    print("# Whoami CPU trial\n")
    print("Forecast before testing:\n")
    print(render(doc).rstrip())
    stopped_below = sum(step is not None and step < target for step in after["breaks"])
    print(f"- **Fine grid:** Median last pass {median(before['last_ok']):g} → {median(after['last_ok']):g} rps. "
          f"Median first failure {before['median']} → {after['median']} rps. "
          f"{stopped_below}/{len(after['breaks'])} doubled-CPU ramps stopped below {target:,.0f} rps.")
    print(f"- **Original grid:** Median first failure {primary['baseline']['median']} → "
          f"{primary['doubled']['median']} rps. Action score **{primary['action']}**.")
    corroborated = sum(w["corroborated_cpu"] for w in after["cpu_windows"])
    if corroborated < 2:
        print(f"- **Post-change CPU attribution:** Inconclusive ({corroborated}/{len(after['breaks'])} fine-grid runs).")


if __name__ == "__main__":
    main()

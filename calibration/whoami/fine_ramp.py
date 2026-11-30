"""Conditional follow-up specified in floor-resolution.md, using the existing ramp runner."""
import experiment


if __name__ == "__main__":
    original = experiment.run.load_config
    def config(name):
        value = original(name)
        value["ramp"] = {"start": 40, "step": 40, "max": 400, "step_seconds": 10}
        return value
    experiment.run.load_config = config
    experiment.sys.exit(experiment.main())

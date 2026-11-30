"""Run the single 10-rps retry specified in low-load-amendment.md."""
import experiment


if __name__ == "__main__":
    command = experiment.steady.steady_command
    def at_ten(container, url, config, rate, seconds):
        return command(container, url, config, 10, seconds)
    experiment.steady.steady_command = at_ten
    experiment.sys.exit(experiment.main())

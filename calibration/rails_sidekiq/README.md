# rails_sidekiq calibration stack

`tests/fixtures/rails_sidekiq/repo` holds only the files the skill's tests cite: Puma, Sidekiq and database
configuration, one controller, one worker, one migration and one policy. It is not a whole Rails app.
`Dockerfile` copies those files unchanged, then lays `overlay/` over them with the minimum needed to boot:
the Gemfile, Rails' own config, routes, models, the base controller and policy, two more migrations and seeds.
Nothing in `overlay/` replaces a fixture file.

`Status#deliver_to_followers`, which the fixture's worker calls but does not define, is written here as a
fan-out: one insert into `feed_entries` per follower of the posting account (20 per account in the seed).
`CalibrationController` is harness-only: `/calibration/ready` for the health check and
`/calibration/queue` for the Sidekiq `push` queue latency that k6 reads at the end of each step.

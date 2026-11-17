FROM ruby:3.3-slim
RUN apt-get update && apt-get install -y --no-install-recommends build-essential libpq-dev libyaml-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /srv/timeline
COPY overlay/Gemfile ./
RUN bundle install --jobs 4
COPY --from=fixture . ./
COPY overlay/ ./
ENV RAILS_ENV=production RAILS_LOG_TO_STDOUT=1

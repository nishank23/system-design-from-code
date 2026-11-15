# Web server: worker processes times threads is the number of requests served at once.
workers ENV.fetch("WEB_CONCURRENCY") { 2 }
threads_count = ENV.fetch("MAX_THREADS") { 5 }
threads threads_count, threads_count
port ENV.fetch("PORT") { 3000 }
preload_app!

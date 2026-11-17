# Harness only: readiness, and the push queue's latency for the k6 probe.
class CalibrationController < ActionController::API
  def ready
    Account.exists?
    head :ok
  end

  def queue
    queue = Sidekiq::Queue.new("push")
    render json: {latency_s: queue.latency, size: queue.size}
  end
end

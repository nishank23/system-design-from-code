class PushWorker
  include Sidekiq::Worker
  sidekiq_options queue: "push"

  def perform(status_id)
    Status.find(status_id).deliver_to_followers
  end
end

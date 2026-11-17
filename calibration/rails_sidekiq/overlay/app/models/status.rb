class Status < ApplicationRecord
  belongs_to :account

  # Fan-out on write: one feed entry per follower of the posting account.
  def deliver_to_followers
    now = Time.current
    rows = Follow.where(followed_id: account_id).pluck(:follower_id).map do |follower_id|
      {account_id: follower_id, status_id: id, created_at: now}
    end
    FeedEntry.insert_all(rows) if rows.any?
  end
end

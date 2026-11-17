class Account < ApplicationRecord
  has_many :statuses
  has_many :follows, foreign_key: :followed_id
end

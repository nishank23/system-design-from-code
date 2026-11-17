# 1,000 accounts; each followed by the next 20 accounts (wrapping round).
now = Time.current
Account.insert_all((1..1000).map { |i| {id: i, username: "user#{i}", created_at: now, updated_at: now} })
Follow.insert_all((1..1000).flat_map do |i|
  (1..20).map { |k| {follower_id: ((i + k - 1) % 1000) + 1, followed_id: i, created_at: now, updated_at: now} }
end)

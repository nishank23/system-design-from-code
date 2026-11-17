class CreateFeedEntries < ActiveRecord::Migration[7.1]
  def change
    create_table :feed_entries do |t|
      t.references :account, null: false
      t.references :status, null: false
      t.datetime :created_at, null: false
    end
  end
end

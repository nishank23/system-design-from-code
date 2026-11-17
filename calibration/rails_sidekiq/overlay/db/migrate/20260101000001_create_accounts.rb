class CreateAccounts < ActiveRecord::Migration[7.1]
  def change
    create_table :accounts do |t|
      t.string :username, null: false
      t.boolean :suspended, null: false, default: false
      t.timestamps
    end
    create_table :follows do |t|
      t.references :follower, null: false
      t.references :followed, null: false
      t.timestamps
    end
  end
end

class CreateStatuses < ActiveRecord::Migration[7.1]
  def change
    create_table :statuses do |t|
      t.references :account, null: false
      t.text :text, null: false
      t.timestamps
    end
  end
end

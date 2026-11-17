require_relative "boot"
require "rails"
require "active_record/railtie"
require "action_controller/railtie"
Bundler.require(*Rails.groups)

module Timeline
  class Application < Rails::Application
    config.load_defaults 7.1
    config.api_only = true
    config.eager_load_paths -= [Rails.root.join("app/javascript").to_s]
  end
end

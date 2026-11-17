Rails.application.routes.draw do
  resources :statuses, only: :create
  get "calibration/ready", to: "calibration#ready"
  get "calibration/queue", to: "calibration#queue"
end

class StatusesController < ApplicationController
  def create
    authorize Status
    status = Status.create!(account: current_account, text: params.require(:text))
    PushWorker.perform_async(status.id)
    render json: status, status: :created
  end
end

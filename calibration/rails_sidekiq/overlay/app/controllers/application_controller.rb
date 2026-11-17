class ApplicationController < ActionController::API
  include Pundit::Authorization

  private

  # No sign-in in the calibration stack: the caller names the posting account.
  def current_account
    @current_account ||= Account.find(params.fetch(:account_id, 1))
  end
  alias pundit_user current_account
end

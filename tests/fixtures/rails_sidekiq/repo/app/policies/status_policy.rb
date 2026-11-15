# Authorisation rules for statuses. Application code, not infrastructure.
class StatusPolicy < ApplicationPolicy
  def create?
    !current_account.suspended?
  end
end

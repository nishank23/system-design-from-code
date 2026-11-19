class ConfirmationJob < ApplicationJob
  def perform(booking_id)
    booking = Booking.find(booking_id)
    SmsGateway.send_confirmation(booking.phone, booking.starts_at)
  end
end

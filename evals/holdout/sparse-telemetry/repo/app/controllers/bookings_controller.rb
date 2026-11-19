class BookingsController < ApplicationController
  def create
    booking = Booking.create!(booking_params)
    ConfirmationJob.perform_later(booking.id)
    render json: booking, status: :created
  end
end

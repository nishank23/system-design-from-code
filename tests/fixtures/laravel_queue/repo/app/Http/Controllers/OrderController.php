<?php

namespace App\Http\Controllers;

use App\Jobs\GenerateInvoicePdf;
use App\Models\Order;
use Illuminate\Http\Request;

class OrderController extends Controller
{
    public function store(Request $request)
    {
        $order = Order::create($request->validate(['total' => 'required|numeric']));
        GenerateInvoicePdf::dispatch($order);

        return response()->json(['id' => $order->id], 201);
    }
}

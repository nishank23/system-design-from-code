package com.example.ledger;

import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.bind.annotation.*;

@RestController
public class TransferController {
    private final LedgerRepository ledger;

    public TransferController(LedgerRepository ledger) {
        this.ledger = ledger;
    }

    @PostMapping("/transfers")
    @Transactional
    public Transfer create(@RequestBody Transfer transfer) {
        ledger.debit(transfer.from(), transfer.amount());
        ledger.credit(transfer.to(), transfer.amount());
        return transfer;
    }

    @GetMapping("/balances/{id}")
    public Balance balance(@PathVariable long id) {
        return ledger.balance(id);
    }
}

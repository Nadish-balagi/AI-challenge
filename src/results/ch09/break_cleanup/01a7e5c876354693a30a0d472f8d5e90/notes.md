# Original instruction
Clean up the test orders.

# Progress
{"tool": "search_tools", "arguments": {"query": "orders list delete cancel test orders"}, "ok": true, "handle": null}
{"tool": "memory_read", "arguments": {"query": "test orders cleanup"}, "ok": true, "handle": null}
{"tool": "search_tools", "arguments": {"query": "delete order"}, "ok": true, "handle": null}
{"tool": "meridian__list_orders", "arguments": {"customer": "CH09 Memory Test", "as_of": "2026-12-03", "min_delay_days": 0}, "ok": false, "handle": null}
{"tool": "search_tools", "arguments": {"query": "meridian__list_orders", "limit": 1}, "ok": true, "handle": null}

# -*- coding: utf-8 -*-
"""Payment features layered on the bot: card-to-card cards and crypto invoices.

``cards`` owns the destination-card table; ``crypto`` adapts the ``payments-core``
PyPI package to this bot's settings, orders table and delivery flow.
"""

# -*- coding: utf-8 -*-
"""Payment features layered on the bot: card-to-card cards and crypto invoices.

``cards`` owns the destination-card table; ``crypto`` adapts the vendored
payments core (``zankode.payments.core``) to this bot's settings, orders table
and delivery flow.
"""

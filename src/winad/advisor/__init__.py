"""The Advisor: ask WinAd questions in plain language (project/advisor.md, milestones A0-A6).

A0 is the provider layer (a local OpenAI-compatible server by default, or your own Anthropic or
OpenAI key) and `winad ask`, which sends a question with an aggregate summary of one stored
session. Later milestones add read-only tools over the store, a redactor and the UI pane.

Nothing here runs during a capture, and nothing here changes the store: sessions are read with
a read-only connection.
"""

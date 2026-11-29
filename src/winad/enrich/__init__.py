"""Optional enrichment: outside reference values placed beside what WinAd observed.

Nothing outside this package imports it, except `winad.cli.main`, lazily, inside the `enrich`
command. Capture, analysis, checks, HAR and the report never load it. No outside call is made
unless the user runs `winad enrich`. See project/enrichment.md.
"""

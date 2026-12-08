"""ARVEN Lab - the research factory (docs/stage_lab.md).

Generates hypotheses about which S7 trades to take, checks them through fixed, logged stages (development -> validation
-> already-seen forward -> incubation on forward trades armed after registration) and writes a report. It never reads the
sealed test, never changes config/live.yaml, never sends anything to Telegram and never lets an LLM decide (rule 9).
"""

# 13. Agents ask the user questions through dvarapala

**Status:** Accepted
**Date:** 2026-11-30

## Context

Agents ask the user to choose: between approaches, a preference, a missing requirement. Claude Code has its own question tool, drawn as a menu in its terminal. ekatva put that menu on the phone by reading the terminal screen and typing keys back. It broke whenever the menu changed shape (a pick-several menu's "Next" row, "Type something", a review step), and it worked for Claude Code only. A hook that copied the question into tmux helped show it, but answering still meant typing keys into a terminal.

dvarapala already asks the user on behalf of agents: one MCP server every agent reaches, a window on the laptop, and ekatva's socket to the phone, where the first answer wins (ADR 7).

## Decision

dvarapala gets a second tool, `ask_user`: one to four questions, each with 2 to 6 options and `multiSelect`. It's checked like a command request (lengths, no invisible characters, no two options alike), shown in the same kind of window, and sent to ekatva with `"kind": "ask"`, so the phone shows the same questions at the same time. The first answer, from either side, goes back to the agent as structured JSON: per question the labels picked and the user's own words. Nothing runs, so it needs no password, and the phone answers it with ekatva's `agents` capability, not `root`.

Agents are told (the tool's description, the server's instructions) to use it instead of a built-in question tool; on the user's machine Claude Code's own one is turned off.

## Consequences

- No screen reading and no keys typed into a terminal: what the agent asked is exactly what's shown, and what's chosen is exactly what it gets.
- Every agent can ask, not just Claude Code.
- The agent waits up to 10 minutes; a dismissal or a timeout is an answer too, and the agent carries on (or asks in the chat).
- Questions aren't logged in `requests.jsonl`: that log is for what ran.

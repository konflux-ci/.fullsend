---
title: <the operation>
type: runbook
description: <what a reader finishes with>
---

# <the operation> — runbook

One job: <the operation, in one sentence>.

## When to use

- <the situation this runbook is for>
- Not: <the neighbouring operation, linked by name>

## Inputs

- Working (this run): `<manifest path>`
- Working (this run): `<owner/repo>`
- Working (this run): `<checkout>`
- Reference (every run): `<path to the tool that does the work>`

## Steps

1. Run `<command with its real arguments>`.
2. Read `<the line, table or diff>` and continue only when `<condition>`.
3. Run `<command>`.

## Check

`<command>` must print `<expected verdict>` and exit `<0 or 1>`.

## Rollback

<what to undo, and what is safe because nothing was merged>

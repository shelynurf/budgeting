# Budget: personal budgeting app (Phase 1)

This is a local, single-user web app for tracking income and expenses by **pay period**. It
imports bank and e-wallet statements and warns you at 80% and 100% of each category's
budget.

All data stays on your computer in one SQLite file. Nothing is sent anywhere.

## Run

```bash
uv run python -m budgeting
```

Then open http://127.0.0.1:5000.

- Data is stored in `data/budget.db`. Back it up by copying that file.
- To use another file, set `BUDGET_DB=path/to/file.db`. To use another port, set `PORT=5001`.

## Use it from other devices (local network)

```bash
uv run python -m budgeting --lan
```

The app is then served on port 8000 to devices on the same Wi-Fi or LAN.

1. The first time, open http://127.0.0.1:8000 **on this computer** and set the app password.
2. On other devices, open the `http://<this computer's IP>:8000` address printed in the
   terminal, and sign in.
3. Windows must allow incoming connections on port 8000. In an admin PowerShell, for Private
   networks only:

   ```powershell
   New-NetFirewallRule -DisplayName "Budget app (LAN)" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow -Profile Private
   ```

   Your Wi-Fi must be set to a **Private** network for this rule to apply. Undo it with
   `Remove-NetFirewallRule -DisplayName "Budget app (LAN)"`.

Stop sharing with Ctrl+C. The password hash is stored in `data/access.json`; delete that file to
reset the password.

## Test

```bash
uv run pytest
```

## Screens

| Screen | What it's for |
|--------|---------------|
| Dashboard | Income, expenses and net for the selected period; budget used per category; 80%/100% status |
| Transactions | List and filter; add manually; edit, split or delete. Each row is marked Manual or Imported |
| Import | Upload one or several statements → review each → confirm. Shows files waiting for review and the import history |
| Playground | Plan future months (spread, drafts, income) and see each month's credit card bill |
| Budgets | **Expected income** and a budget per expense category for the selected period, plus **defaults** that fill every new period automatically. A **Max budget** card compares your expense budgets and spending with the period's income |
| Periods | Create periods on any date (past ones too), with an optional fixed end date; transactions outside every period show as "No period" |
| Categories | A tree of categories and subcategories of any depth: add, rename, move, delete |
| Rules | Auto-categorize or ignore imported rows by keyword; test a description; re-apply to past imports |

## Menu, theme and settings (version 014)

- The menu is a **sidebar** on the left with an icon per page. **Hide menu** (bottom of the sidebar)
  shrinks it to icons only; point at an icon to see its name. On a phone the sidebar opens from the
  **Menu** button. The sidebar stays in place while you scroll, so Settings is always one tap away.
- Round **Go to top / Go to bottom** buttons sit at the bottom right of every long page.
- The sun/moon button in the top bar switches light and dark. **Settings › Appearance** has
  System / Light / Dark and "Hide the menu". These are saved per device (a cookie), so your phone and
  computer can differ.
- **Settings › Profile & account**: your display name (shown in the menu), change the network
  password, and **Sign out all** devices.
- **Settings › Rules** is the old Rules page (same address, `/rules`).
- The Dashboard shows 4 key figures, a "needs attention" line, spending per category, recent
  transactions and the max budget; the two charts are under **Charts**.

## Clear budgets (version 015)

On **Budgets**, **Clear budgets** empties the selected period's expense budgets and/or expected
income, and optionally the defaults for new periods. Other periods, transactions, categories and
Playground plans are not changed. Right after clearing, **Undo** puts everything back; the undo is
dropped as soon as you save, copy or fill budgets for that period. The small × inside a budget field
empties just that field (then press Save budgets).

## Paid for friends (version 016)

When one payment covers other people too (a shared Netflix, a group dinner), record the full
payment, then choose **Share with friends…** from its ⋮ menu on Transactions. Enter your own share
and category, and how much each friend owes (**Split equally** fills it in). The payment becomes one
transaction per share with the same date and card status, so the card bill still matches; your share
stays in its category and each friend's share goes to **Paid for friends**.

- Until a friend pays you back, their share counts as your expense.
- When they pay, either record it on **Owed to me** (**Record repayment**) or, if the transfer is
  already imported, choose **Link as repayment…** from its ⋮ menu. A repayment is not income: it
  lowers Paid for friends in the period of the original purchase (oldest shares first), so once
  everyone has paid, that category is back to zero. Anything above what they owe stays as income.
- **Owed to me** shows what each friend still owes; the menu badge counts friends with something
  open, and the dashboard shows the total. **Forgive** stops counting a share as owed (it stays your
  expense); **Unlink repayment** turns a linked transfer back into income.
- To change a share's amounts, delete the share transactions and share the purchase again.

## One transfer, several repayments (version 019)

- **Split a friend's transfer across purchases.** If one transfer pays back more than one shared
  purchase (say Netflix and Dinner), open **Split** on it. Each part has a **Repayment for** picker
  and an optional **From** name. One **Save split** splits the transfer and links each part, to
  different purchases or the same one. A part never links more than is left; the rest stays income.
- **Split works on a linked transfer too.** The old link is replaced by the ones you pick per part.
- **No thin line on budget bars.** The 80% marker is gone from category bars; the colours still show
  ok / almost used / fully used / over. The Max budget card keeps its "Budgets use N%" line.

## Imports, full budgets and group shares (version 018)

- **Add / Skip toggle.** In the import review, a new row has one button: tap it to skip the row,
  tap again to add it back (your edits stay). **Split** is still next to it. The **Skipped** chip
  shows the rows you're skipping. **Add all new** undoes **Skip all new**.
- **Skipped rows are kept.** After **Confirm import**, rows you skipped stay with that import. Open
  it from **Import › Recent imports** ("N skipped · add later") and press **＋ Add** on any of them.
- **Possible match.** If a bank row has the same date, amount, type and category as a transaction
  you typed in by hand, it shows as **Possible match** with your entry beside it. Choose **Same**
  (nothing is added; your entry is linked to the bank row) or **Different** (it's added). Confirm
  stays off until each one is decided. **All same** / **All different** decide them all.
- **Fully used.** Spending exactly the budget is shown in blue as "Fully used", not red. Red and
  "over budget" start at Rp 0.01 above the budget.
- **Share with friends** asks only for *my share*; the friends' share fills in as the rest (tap
  **Edit** to change it) and becomes one debt, with an optional label. On **Owed to me** each shared
  purchase is one card: record any number of repayments (with an optional "from" name), or link an
  imported transfer with **Link as repayment…** and pick the purchase. Shares saved per person
  before 018 still show and work.

## Google sign-in (version 017)

In network mode (`serve-lan.ps1`) you and the family members you invite can sign in with Google
instead of typing the app password. Google is only asked *who* is signing in; no budget data is
sent to Google, and no Google script is loaded on the app's pages.

**Where it works for now**: on the computer that runs the app, at `http://localhost:8000`.
Phones on home Wi-Fi (`http://192.168.x.x:8000`) keep using the app password, because Google only
accepts `localhost` or an HTTPS address with a real domain name. Once the app has such an address
(for example Tailscale Funnel, a later step), fill in **Public address** and phones get the Google
button too. On that public address the app password is not offered.

### Set it up (once, about 15 minutes)

1. Open https://console.cloud.google.com and create a project, e.g. "Budget" (free, no card).
2. **APIs & Services › OAuth consent screen**: user type *External*, app name "Budget", your
   email as support and developer contact. Leave the publishing status on **Testing** and add
   your Gmail and every family member's Gmail under **Test users**.
3. **APIs & Services › Credentials › Create credentials › OAuth client ID**: type *Web
   application*. Under **Authorized redirect URIs** add the addresses shown on the app's
   **Settings › Sign-in** page (at least `http://localhost:8000/auth/google/callback`). Create,
   then copy the **Client ID** and **Client secret**.
4. Start the app with `serve-lan.ps1`, open `http://localhost:8000` **on the PC**, sign in with the
   app password, and go to **Settings › Sign-in**. Enter your Google email (you become the owner),
   the client ID and the client secret, and press **Save Google settings**. The page should say
   *Google sign-in is on*. (These settings can only be changed on the PC itself.)
5. Under **Members**, add family members' Google emails.

### Who can do what

- **Owner** (the Google email in the settings, or anyone signed in with the app password):
  everything, including Members, the app password, "Sign out all" and the profile name.
- **Members**: every budget page (transactions, import, budgets, periods, categories, rules,
  playground, owed to me). Not the sign-in settings, members, the app password, "Sign out all"
  or the profile name.
- Removing a member signs them out on their next page load. Anyone else who signs in with Google
  sees "This Google account doesn't have access to this budget".
- Sign-ins last 30 days and survive restarts. **Settings › Sign out all** ends every session,
  members included.

### Keeping it safe

- The client ID, secret and your owner email are stored in `data/google.json`; the key that signs
  sessions is `data/session.key`. Don't share these files or upload them anywhere. Deleting
  `data/session.key` signs everyone out.
- **Secret leaked?** In Google Cloud Console › Credentials, open the OAuth client, add a new
  secret and delete the old one, then paste the new secret on Settings › Sign-in.
- **Lost access to your Google account?** On the PC, sign in with the app password (or run the
  app normally with `uv run python -m budgeting`, which needs no sign-in), open Settings ›
  Sign-in and change the owner email. The old owner's sessions stop working at once.

## Max budget (income)

The Budgets tab lists income categories too: *expected this period*, *received so far* and a
default. The **max budget** is the period's income: for each income category, the larger of
expected and received. The card at the top shows:

- budgeted expenses vs max budget → *Unallocated* or **Over-allocated**;
- spent so far vs max budget → *Left of income* or **Overspent**;
- a bar (green under 80%, amber 80–100%, red over 100%).

The Dashboard shows the same figure as **Left of income**. Income never raises budget alerts.

## Category rules

Rules live in `data/category_rules.json` (or set `BUDGET_RULES`). You can edit them on the **Rules** screen or
by hand. They are grouped: **General** applies to every import, and an origin group (for example `GoPay`)
applies only to statements whose source is, or starts with, that origin. A row is checked against its
origin group first, then General, and the first rule whose keyword appears in the description (ignoring
case) wins:

```json
{"groups": [
  {"origin": null, "rules": [
    {"keyword": "kantin", "action": "category", "category": "Food > Eating Out", "type": "any"},
    {"keyword": "TARIKAN ATM", "action": "ignore", "type": "any"}]},
  {"origin": "GoPay", "rules": [
    {"keyword": "Ditransfer ke", "action": "ignore", "type": "any"}]}
]}
```

The older `{"rules": [...]}` format still works and is read as General.

`type` can be `any`, `expense` or `income`. If the JSON is invalid, the last valid rules keep working
and the Rules screen shows the error.

## Credit card

- Mark a purchase as **Paid by credit card**. Choose **Billed in** (*This period* or *Next month*)
  and the number of **Installments** (1–36). Example: a Rp 15,000,000 phone on 10 Nov, next
  month, 3× → Rp 5,000,000 in Dec, Jan and Feb (whole Rupiah; the first installment takes any
  remainder).
- A card purchase **doesn't reduce any budget on its own date**; it shows "Card · awaiting bill".
- Mark the bank's bill payment as **Credit card bill payment** (or use the rule action "Credit
  card bill payment"). It pays the card items that are due, **oldest first** (also unpaid ones
  from earlier months), and each paid amount counts in the purchase's **own category**, in the
  period of the payment. Whatever is left of the bill (interest, fees) counts under **Credit Card**.
- **Pending on card** (version 013): from the purchase date, each unpaid card item shows as
  *pending* against its category's budget in the period it's billed in. Example: Shopping budget
  Rp 700,000 next period, a Rp 300,000 perfume billed next month → "+ Rp 300,000 pending on card",
  remaining Rp 400,000. When the bill is paid, the amount moves from pending to spent, so the
  remaining amount stays the same. The 80% / 100% warnings count spent + pending ("incl. card").
  Items still unpaid after their period ends show as pending in the current period
  ("carried from …"). Ended periods show no pending, only a "not paid in this period" note.
- Changed in version 013: card items **no longer raise** their month's budget (before, installments
  and "next month" items were added as "own + planned = effective"). Spending totals don't change.
- The Dashboard shows "Credit card bill this period: Rp X · paid Rp Y · awaiting Rp Z".
- Changed in version 010: before, a card purchase counted in full in its own period. After the
  upgrade the Dashboard lists, once, any period whose totals changed.

## Playground

Plan budgets for the coming months: add an item (month, category, amount, note) to any month.
It counts in the budgets of the period that **ends** in that month (an open period covers its
first month through today's month; later months show "No period yet" until you create them).

- **Spread over N months**: e.g. Lebaran savings Rp 6,000,000 over 4 months → Rp 1,500,000 each;
  edit or delete the whole group from any part.
- **Draft (what-if)**: shown faded, never counted.
- **Income** items (e.g. THR) raise that period's expected income and max budget.
- Card installments show here too (read-only, with what is still pending on card), plus the
  monthly **Credit card bill** total. They don't add to the planned budget.

## Amounts

Every amount field accepts a calculation, for example `502325-100000` or `(150000+25000)*2`. A live
preview shows the result, and the result is what gets saved.

## Upgrades

When a new version changes the database, the app first copies `data/budget.db` to
`data/budget.backup-YYYYmmdd-HHMMSS.db`, then upgrades it in place.

## Statement import

- **BCA e-statement PDF**: the parsed rows are checked against the statement's MUTASI CR/DB
  totals.
- **GoPay transaction history PDF**: the transaction ID is used to recognise re-imports, and
  the rows are checked against Total pemasukan/pengeluaran.
- **blu (BCA Digital) statement PDF** and **Jago monthly statement PDF** (all pockets; uses each row's ID#):
  both are checked against the statement's income and expense totals.
- **Other banks**: CSV or Excel files with a date column and an amount (or debit/credit)
  column, or a text PDF with one transaction per line (best effort).
- Images and scanned PDFs are not supported yet.

When you re-import a file, every row is labelled:

| Label | Meaning |
|-------|---------|
| **New** | Not saved yet |
| **Saved** | Already saved and unchanged. It won't be added again |
| **Out of sync** | Saved, but edited or split since. Choose *Keep saved* (default) or *Overwrite* |
| **Deleted** | Saved before, then deleted. Choose *Skip* (default) or *Save again* |

Use the same **source** name for every import from the same account. The source is detected
automatically for BCA and GoPay.

Put your own sample statements in `samples/`. That folder is gitignored.

## Return to the row and date tab (version 020/021)

- After you edit, split, share, link, delete, restore or forgive a transaction, Transactions opens again at the row you were on and highlights it for about 2 seconds. If the row is gone, the list lands on its neighbour. Editing from Dashboard Recent or Playground returns you to that page.
- While you scroll Transactions sorted by date, a small dark tab next to the scroll bar shows the date of the first row you can see. It fades about 1.5 seconds after you stop. It is hidden for other sorts.

## Rule order (version 022)

- Within a group, rules are checked from top to bottom and the first match wins; a row's origin group is checked before General.
- Drag a rule by the handle on its left to change the order (works with a mouse and on a phone). With the keyboard, focus the handle and press the up or down arrow. Then press Save rules.

## All periods, kept filters, remembered date (version 023)

- On Transactions, the period picker in the top bar has **All periods** first. It stays selected on Transactions until you pick a single period. Dashboard and Budgets still use one period.
- Changing the period on Transactions keeps your search, category, type chip, origin and sort.
- After you add a transaction, the next Add form starts on the same date (in this browser, until the end of the day). Tap **Today** next to the date to go back to today.

## Budgets as bars and a cleaner phone layout (version 024)

- Budgets shows each category as a bar, like the Dashboard. Categories with a budget come first; the rest are listed under **No budget** with a **Set budget** button. On a PC each row has a ⋮ menu (Edit, Remove); the old table is still there as **Edit all at once**.
- On a phone (narrower than 760 px) lists are one line per item, and tapping an item opens its own page with every detail and its actions: budget categories, transactions (Edit, Split, Share, Link, Delete), Dashboard categories and recent transactions, and Playground items. There are no ⋮ pop-up menus on a phone.
- Transactions on a phone: a **Filters** button opens the filters on their own page (with a count of active filters), and the totals are one line.
- Playground on a phone: empty months take one line with **+ Add**, which opens an add page.

## Pending on card, Owed to me, period names (versions 025-027)

- **025:** Transactions has a **Pending on card** chip: the card purchases billed in the selected period, with the date
  you bought them and whether the bill has paid them (awaiting, partly paid, or paid on a date). Items still unpaid from
  an earlier bill are listed in the current period as "carried from". The Dashboard's Credit card bill card and its
  pending list link there.
- **026:** Owed to me shows the 3 latest purchases (and the 3 latest repayments of each) with **Show all** for the rest.
  A purchase's name or date, and each repayment, opens its row in Transactions (on a phone, the transaction page).
- **027:** a period can have a name (up to 40 characters), set on Periods. The name is shown instead of the dates,
  with the dates beside it.

## Project docs

The spec, plan and tasks are in `specs/001-budget-tracking/`. The project principles are in
`.specify/memory/constitution.md`.

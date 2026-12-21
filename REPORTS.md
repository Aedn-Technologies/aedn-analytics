# Aedn Analytics report catalogue (v9.2.29)

82 reports for hotels running OPERA PMS on-premises (OPERA PMS 5.6.x.x on-premises, verified on 5.6.19.x with Oracle Database 12.2; not OPERA Cloud): 43 from the history warehouse (refreshed every 15 minutes and after night audit) and 39 read live from OPERA when opened. Every report opens in Metabase and prints from the Print portal.

**Source**: *History* = analytics warehouse; *Live* = read from OPERA at that moment, nothing stored. **Access**: the group of staff who can open it (Revenue, Operations, Guest names, Finance, Security). Reports in *Guest names* show names on screen and print only; the warehouse holds no guest names.

## Revenue and statistics (19)

Performance, pace, pickup, forecast and rate codes.

| Report | What it shows | Filters | Source | Access |
|---|---|---|---|---|
| **Managers Report** | The Manager Flash for a business date (latest if empty): day, month and year to date vs last year. | Business date | History | Revenue |
| **Statistics Matrix** | Room nights and revenue by month, market, rate code, room type and country. Default: this month. | From, To, Market code | History | Revenue |
| **Revenue by Market Code** | Rooms and revenue per market code: totals for the period, then by stay date. Default: this month. | From, To, Market code | History | Revenue |
| **Booking Pace** | What was on the books on a snapshot date (today if empty) for a range of stay dates (next 30 nights if empty), against the same point last year (364 days earlier, same weekday). Optional room type and market filters. | Snapshot date, Stay from, Stay to, Room type, Market code | History | Revenue |
| **History and Forecast** | Closed nights from the night audit, then the forecast, day by day. Default: last 14 and next 30 nights. | From, To | History | Revenue |
| **Management Overview** | Four charts on one page: occupancy (last 30 nights and forecast), bookings on the books vs last year, room revenue by month vs last year, revenue by market this month. | - | History | Revenue |
| **Group Blocks and Allotments** | Group blocks and tour-operator allotments: rooms held vs picked up, cut-off dates, and actual block rooms by night. Default: the next 90 nights. | Nights from, Nights to | Live | Revenue |
| **Daily Pickup** | What was booked and cancelled on the chosen days (default yesterday), by stay month, in rooms and room revenue - plus net pickup per day over the last 30 days. Rebuilt from booking and cancellation times in the warehouse. | Booked from, Booked to | History | Revenue |
| **Forecast Changes** | For the next nights (default 14): rooms on the books and the forecast now, against a week ago (change the comparison with Compare with, days ago), with the pickup and last year's occupancy on the same weekday. Answers 'what changed since last week'. Updated with every refresh. | Nights ahead, Compare with (days ago) | History | Revenue |
| **Forecast by Market and Room Type** | Rooms on the books for the coming nights (default: the next 14) by market and by room type, with room revenue and ADR, against the same time last year (bookings held 52 weeks ago for the same weekdays). Updated with every refresh. | Stay from, Stay to | History | Revenue |
| **Occupancy by Day of Week** | Which nights of the week fill and which do not: paid and total occupancy, guests, arrivals and ADR for each weekday, against the same weeks last year. Default: the last 13 weeks (91 nights) to the last closed night. Useful for staffing and for weekday offers. | From, To | History | Revenue |
| **Group Quote Check** | Before quoting a group: does it earn more than the guests it would push out? Enter arrival, nights, rooms per night and the group rate (per room per night). Uses the forecast for those nights; empty rate = the expected rate of other guests. | Arrival, Nights, Rooms per night, Group rate per room | History | Revenue |
| **Revenue from Extras** | Non-room revenue (spa, excursions, shop, upgrades and other charges) by month and by transaction code, per occupied room and per guest night, against last year. Room charges, payments and any codes you exclude (for example package food and beverage) are left out. | - | History | Revenue |
| **Specials Statistics** | Night-audit figures for reservations with a special request (anniversary, honeymoon, crib ...): rooms, persons, arrivals, no-shows, cancellations and room, food and other revenue, for the business date (latest if empty), the month to date and the calendar year to date. Same figures as OPERA's Specials Statistics report. | Business date | History | Revenue |
| **Rate Code Performance** | Which rate codes sell: room nights, revenue, ADR, guests, length of stay and how far ahead guests book, fiscal year to date against the same dates last year, and the next 6 months on the books. Lists rate codes open for sale with no stays. Filters: status today (default All), room type, class, category, the rate code's market and source, rate code. Updated after each night audit. | Status, Room type, Rate class, Rate category, Market (rate code), Source (rate code), Rate code | History | Revenue |
| **Rate Code Details** | How each rate code is set up in OPERA (class, category, market, source, sell dates, minimum stay, commission, transaction codes, room types) and its prices by season and room type (1, 2 and 3 adults, extra adult and child), with OPERA's rate classes and categories. Filters: status today (default Active; Not yet on sale, Ended, Inactive or All), stay period (codes and seasons priced in it), class, category, rate code. Copied from OPERA each night. | Status, Stay from, Stay to, Rate class, Rate category, Market (rate code), Source (rate code), Rate code | History | Revenue |
| **Daily Rates** | The rate for each night, by rate code and room type: 1, 2 and 3 adults, extra adult and extra child, from the rate seasons copied from OPERA each night. Room type and rate code take one or more codes separated by commas. Default: today and the next 364 nights. | Nights from, Nights to, Room types (comma list), Rate codes (comma list) | History | Revenue |
| **Rate Restrictions** | Restrictions set in OPERA by date: closed, closed to arrival or departure, minimum and maximum stay, advance booking - by room type and rate code or category, named as on OPERA's Restrictions screen. Copied from OPERA each night for the next 400 days. Default: the next 30 days. Empty = no restriction set in OPERA for those dates. | From, To, Room type, Rate code | History | Revenue |
| **Business Outlook** | How the business is doing and where it is heading: the fiscal-year projection with its likely range against last year and budget, momentum, pace, leakage, the forecast's own track record, 24-month trends and ranked signals on where marketing could help. All figures recalculated after each refresh. | - | History | Revenue |

## Monthly reports (7)

Month-end and fiscal-year views by region, country, source and room type.

| Report | What it shows | Filters | Source | Access |
|---|---|---|---|---|
| **Paid Room Nights by Region** | Paid room nights (complimentary and house use excluded) by guest region for the month and fiscal year to date, against last year and the budget entered by finance. Default: the latest month. | Month (any date in it) | History | Revenue |
| **Room Nights by Country** | Paid room nights and room revenue by country inside a group of countries (for example Latin America, Europe or the Caribbean) for the month and fiscal year to date, against last year. | Month (any date in it), Country group | History | Revenue |
| **Paid Occupancy by Source** | Paid room nights for every booking source, month by month across the property's fiscal year, grouped by type, with each source's share. Default: the current fiscal year. | Fiscal year (any date in it) | History | Revenue |
| **Stays by Source (month)** | Every reservation with nights in the month: booking type and source, guest, nights and room revenue inside the month, country and state, room type booked and stayed. Live from OPERA's night-audit records. Default: the latest month. | Month (any date in it) | Live | Revenue |
| **Room Category Performance** | For each room type: rooms, available nights, paid room nights, % used, true revenue, revenue per room, ADR and RevPAR for the month. Default: the latest month. | Month (any date in it) | History | Revenue |
| **Room Type Upgrades by Source** | Room nights where the guest stayed in a different room type from the one booked, by booking type, for the month (OPERA's booked vs occupied room type; no manual labels). Default: the latest month. | Month (any date in it) | History | Revenue |
| **USA Guest Origin by State** | Paid room nights from US guests by state, month by month across the fiscal year, as recorded by OPERA's night audit. Default: the current fiscal year. | Fiscal year (any date in it) | History | Revenue |

## Guests and partners (8)

Repeat guests, booking behaviour, agents and channels.

| Report | What it shows | Filters | Source | Access |
|---|---|---|---|---|
| **Stay Patterns** | Guests per room, revenue per guest night, length of stay, lead time and repeat guests. Default: the last 12 months. | Arrivals from, Arrivals to | History | Revenue |
| **Booking Window** | How far ahead guests book, by booking source and travel agent. Default: arrivals in the last 12 months. | Arrivals from, Arrivals to | History | Revenue |
| **Cancellations by Agent** | Which partners cancel or no-show most, and how close to arrival. Default: arrivals in the last 12 months. | Arrivals from, Arrivals to | History | Revenue |
| **Guest Loyalty Explorer** | Every guest by how many times they have come back: when they like to travel, how long they stay, how far ahead they book, who brings them, where they come from, what they book and whether they are still coming. One person with several OPERA profiles is counted once, back-to-back reservations are one visit, and complimentary / house-use stays are left out. Anonymous profile numbers only. | Visits, Guests, Status, Usual travel month, Country code (e.g. US), Market code | History | Revenue |
| **Repeat Guests** | First visit vs repeat guests by arrival month: stays, nights, room revenue and revenue per guest night, with last year; loyalty bands and how often guests come back. Main guest of each reservation, anonymous profile numbers only. Default: this fiscal year to the last night loaded. | Arrivals from, Arrivals to | History | Revenue |
| **Accompanying Guests** | OPERA's accompanying guests (profiles added to a reservation), paid vs comp & house use (from the main reservation), by month vs last year, and what paid rooms earn with and without them. Default: this fiscal year to the last night loaded. | Nights from, Nights to | History | Revenue |
| **Net Rate after Commission** | Average rate per paid room night, step by step: total rate incl. room tax, room tax, net rate (excl. tax), the package F&B and other part, the accommodation rate, commission (from the verified commission rules - 0 where none applies) and net rate after commission. By month vs last year, booking source, travel agent and market. Default: this fiscal year to the last night loaded. | Nights from, Nights to | History | Revenue |
| **Block Cut-off Watch** | Group blocks reaching their cut-off date within the next days (default 30) with rooms still not picked up - release or chase them in time. | Days ahead | Live | Revenue |

## Front office (17)

Same-day lists read live from OPERA when opened.

| Report | What it shows | Filters | Source | Access |
|---|---|---|---|---|
| **Arrivals** | Everyone arriving on the chosen date (today if empty): name, VIP, ETA, room, rate, agent / company. Status shows who is still expected and who has checked in. Guests who have already checked out are left out (Show = All incl. checked out lists them; check-outs are in the Departures report). | Date, Show | Live | Guest names |
| **Guests in house** | Everyone checked in right now, by room. | - | Live | Guest names |
| **Departures** | Everyone leaving on the chosen date (today if empty), by room: guests still due out and guests already checked out. Show = Not yet left or Checked out narrows the list. | Date, Show | Live | Guest names |
| **Guest Notes, Traces and Alerts** | Comments, special requests, traces, alerts and preferences for arriving guests (date, today if empty) and for everyone in house. | Arrival date | Live | Guest names |
| **Special Requests** | Reservations with a special request (anniversary, honeymoon, crib, late check-out ...), ordered by room number, then special request. Default: arriving today. Show = In house now lists guests checked in (the dates are then not used). Special request = one code, or All. | Arrival from, Arrival to, Special request, Show | Live | Guest names |
| **Special Request Codes** | The property's special request codes and descriptions as set up in OPERA, with how many reservations arriving in the next 30 days carry each one. | - | Live | Revenue |
| **Guest Communication List** | Guests to write to, with their e-mail address: Pre-arrival = arriving in 3 to 5 days, Arriving today, Departing tomorrow - counted from the date (empty = business date). Name, e-mail, arrival, departure, room, room type, adults, VIP, confirmation and special requests. Read live from OPERA and never stored; download as CSV for a mail merge. | Send, Counted from, Guests | Live | Front office - guest contact |
| **Rooming List** | Every guest booked in a group block, by block and room. Enter a block code for one group, or leave it empty for all blocks. Default: arrivals today to 30 days ahead. | Block code, Arrivals from, Arrivals to | Live | Guest names |
| **Cancellation List** | Reservations cancelled in the period: when, reason, how far ahead, and the booked room revenue lost. Default: yesterday and today. | Cancelled from, Cancelled to | Live | Guest names |
| **No-show List** | Guests who did not arrive, by arrival date, with guarantee and booked room revenue. Default: last night. | Arrivals from, Arrivals to | Live | Guest names |
| **Birthdays** | In-house and arriving guests whose birthday falls during their stay in the period (day and month only; no year or age). Default: the next 7 days. When OPERA encrypts birth dates, upload OPERA's Birthday report file in the Print portal (Birthdays) or drop it in imports\birthdays. | From, To | Live | Guest names |
| **Accompanying Guests - Staying** | Accompanying guests staying on a date (today if empty), with the main guest, room, rate code and market. | Date | Live | Guest names |
| **Top Repeat Guests** | The 300 guests with the most stays: stays, nights, the month they usually travel, last departure and current or next stay. Status = Lapsed lists regulars not seen for 2 years and not booked - the win-back list; Usual month picks guests who usually travel in that month (for offers before it). | Status, Usual travel month, At least ... stays | Live | Guest names |
| **Repeat Guests - Direct, Full Rate** | Repeat guests counted on direct, full-rate stays only: no complimentary or house-use stays, no discounts, no military or travel-agent rate codes and no travel agent on the booking. For offers and recognition aimed at guests who book direct. | Status, Usual travel month, At least ... direct stays | Live | Guest names |
| **Possible Duplicate Profiles** | Guests who seem to have more than one OPERA profile - same surname and first name, and the same birthday where OPERA has one. Merge them in OPERA (Profiles - Merge) so stays, preferences and loyalty sit on one profile. Only profiles with a stay or booking here. | Matched on | Live | Guest names |
| **Groups In House** | Every group block with guests in house right now: rooms, adults, children, total guests, named accompanying guests, and rooms that arrived or leave today. Then the rooms and guests of each group (type a block code for one group). | Block code | Live | Guest names |
| **In-House Guests by Company or Party** | Everyone checked in right now, grouped by company (else group block, party or travel agent), by room: confirmation, CRS number and the folio numbers produced so far. Company or party = part of a company, travel agent, block or party name or code (empty = everyone). | Company or party | Live | Guest names |

## Rooms and operations (12)

Room status, maintenance, housekeeping and the operations forecast.

| Report | What it shows | Filters | Source | Access |
|---|---|---|---|---|
| **Room Status** | Every room's status right now: clean / dirty / inspected, out of order, vacant / occupied. | - | Live | Operations |
| **Out of Order / Out of Service** | Rooms out of order or out of service from the chosen date (today if empty), with reason and remarks. | From | Live | Operations |
| **Out-of-Order Revenue Lost** | Out-of-order rooms on nights the hotel was full, valued at that night's average rate - what maintenance delays cost. Default: the last 90 nights. | From, To | History | Revenue |
| **Room Upgrades** | Nights where the guest stayed in a different room type from the one booked: summary by room type, then every upgraded night with the room number, and every room move (room changed from one night to the next). From the night-audit records; no guest names. Default: the last 90 nights. | From, To | History | Operations |
| **Maintenance Work Orders** | Work orders still open (oldest first), housekeeping maintenance requests, and work orders completed in a period with how long they took. Default: completed in the last 30 days. | Completed from, Completed to | Live | Operations |
| **Room Keys Log** | Room keys cut through the door-lock interface, from OPERA's activity log: when, which room, new / duplicate / changed / moved, how many keys, encoder, valid until, OPERA user and workstation, with checks. No guest names. Default: yesterday and today. | From, To | History | Security |
| **Attendant Sheets** | Today's rooms by housekeeping section, with the section's attendants: departures, stayovers, arrivals, VIPs, guests and credits. Enter a section code for one sheet, or leave it empty for all. | Section code | Live | Guest names |
| **Room Upgrade Log** | Every room type change from OPERA's activity log: when, who, which workstation, what changed, and whether the guest is in a better type than the one paid for. Default: yesterday and today. | From, To | Live | Security |
| **Room Moves Log** | Every room move from OPERA's activity log, live: when, who, which workstation, confirmation, from room to room, room type before and after, booked type, room now and the reason if one was written. Show = All room changes adds first room assignments and unassignments. Default: yesterday and today. Moves between nights are also in Room Upgrades (night-audit records). | From, To, Show | Live | Security |
| **Occupancy Forecast** | For each night of the period: arriving and departing rooms and guests, rooms occupied, guests in house, out of order rooms, occupancy (of all rooms and of rooms available), block rooms not yet picked up and the groups in house; then week by week (Sunday to Saturday) and the groups with nights in the period. Default: the next 14 nights; up to 120. Bookings and blocks refreshed every 15 minutes. No guest names. | From, To, Groups | History | Operations |
| **Weekly Occupancy Sheet** | The hotel's weekly occupancy report: one block per week, Sunday to Saturday across - arriving and departing rooms and guests, total rooms occupied, guests in house and occupancy % - with the week's average, then the groups with their arrival and departure. Default: 4 whole weeks from the coming Sunday. Same figures as the Occupancy Forecast (bookings refreshed every 15 minutes). | From (a Sunday), To (a Saturday), Groups | History | Operations |
| **Guest Forecast for Operations** | Guests and rooms expected each day for the next 90 days, with arrivals and departures - for kitchen, bars, housekeeping and purchasing. Expected = on the books plus the forecast pickup (with its likely range); guests = rooms x guests per room on the books. No revenue figures. | - | History | Operations |

## Finance and controls (19)

Ledgers, payments, audit checks, group reconciliation and commission.

| Report | What it shows | Filters | Source | Access |
|---|---|---|---|---|
| **Deposit Ledger** | Deposit postings between two business dates (today if empty) and deposits held for guests not yet arrived. | From, To | Live | Finance |
| **Deposit Coverage** | Future arrivals by month: room revenue on the books against deposits already held. Low coverage = bookings at risk. | - | Live | Finance |
| **Accounts Aging** | Open balance on every accounts-receivable account, by age of invoice, as of today's business date. | - | Live | Finance |
| **Changes Log** | Who changed what, and when: every reservation change (rate, dates, room type, status, source...) and every financial correction with a reason, from OPERA's own activity log. Default: yesterday and today. | From, To | Live | Security |
| **OPERA User Accounts** | Every OPERA login tied to this property: active, inactive, locked or expired, and how much it was used here in the last 90 days. Shows leavers' logins that are still active and old logins still in use. Who is logged in on which workstation, and logins open on several workstations at once. Login names only. | - | Live | Security |
| **Trial Balance** | OPERA's own trial balance for one business date: each ledger's debits, credits and net, for the day, month to date and year to date, and every transaction code. Default: the last closed day. | Business date | Live | Finance |
| **Cashier Report** | Cashier shift closures (cash and cheques received, paid outs, drops, differences) and every cashier's postings and payments by transaction code. Default: the last closed day and today. | Business date from, Business date to | Live | Finance |
| **Tax Collected** | Tax posted in the period from OPERA's tax transaction codes (GCT, room tax, bar tax and the like): by month and code for filing, by code, per bill, and checked against OPERA's trial balance. Tax codes are found from OPERA's transaction-code groups (setting TAX_TRX_GROUPS to choose them). Default: last month to the last closed day. | Business date from, Business date to | Live | Finance |
| **Flash Revenue Check by Code** | Why the flash revenue lines do not add up to OPERA's Total Revenue: the difference, and every revenue code that is left out, lost on a line the flash does not have, or not mapped. | Business date | History | Finance |
| **Night Audit Close** | Did the day close cleanly? Business date status and ledgers for the last two weeks, the night audit steps for one date, and reservations the audit flagged. Default: the last closed day. | Audit date, Status from, Status to | Live | Finance |
| **Comp & House Use Stays** | Complimentary and house-use stays with nights in the period: who, which room type, rate code and market, nights and guests, and who authorised the reservation when OPERA records it. Totals by type and market. Default: this month to the last closed night. | Nights from, Nights to | Live | Finance |
| **Group Reconciliation** | Each group block: OPERA's group statistics revenue, everything charged to the master and member folios, payments, amounts moved to the city ledger and the balance left, with checks and the review state. Figures are read from OPERA every hour (Print portal > Group reconciliation: Refresh from OPERA for the latest, and to record and verify reviews). Default: blocks staying from 60 days ago to 14 days ahead. | Block code, Staying from, Staying to, Check | History | Finance |
| **Group Reconciliation Reviews** | Every reconciliation review recorded in the Print portal: result, agreed amount, reference, who entered it and who verified it, with OPERA's figures at the time. | Entered from, Entered to | History | Finance |
| **Commission (Accounting)** | Travel-agent commission confirmed and paid by accounting, entered in the Print portal: by agent and month, open lines, and the commission rules used by the Net Rate report. | Arrivals from, Arrivals to | History | Finance |
| **Revenue Integrity Checks** | Night-audit exceptions that can mean lost income: guests who stayed with no room charge posted, paid nights with no room revenue, room type changed without a rate change, discounts with no reason code, early departures with the room revenue given up. Default: last night. | From, To | Live | Finance |
| **Rate Overrides and Discounts** | Who changed a reservation's rate, when and by how much (OPERA's change history), discounts on stays in the period with their reason, and fixed rates that differ from the rate code's own amount. Default: the last 7 days. | From, To | Live | Finance |
| **Credits and Vouchers** | Credit and voucher payment codes (future-stay credits, resort credits, deposit vouchers and the like): amounts used to pay, amounts given back or issued, and the net, by code and by month. Default: the last 12 months. | From, To | Live | Finance |
| **Payments by Method** | Money received by method (card, cash, wire, direct bill, vouchers and credits, cheques) by month and by payment code, from the guest and deposit ledgers, net of refunds and reversals; deposit transfers are left out so nothing counts twice. Optional card-fee estimate. Default: the last 12 months. | From, To | History | Finance |
| **Channel Value - Gross and Net** | What each channel and travel agent really brings: gross room revenue, commission (confirmed by Accounting, else from verified commission rules) and net room revenue. Net rate codes carry no commission. Agent bookings with neither are shown as 'commission not recorded' - their net is overstated until a rule or line is entered in the Print portal (Commission). | - | History | Finance |

## Also included

- **Dashboards**: executive dashboard (occupancy, ADR, RevPAR, revenue vs last year), management overview.
- **Daily packs**: Manager Flash after night audit, front-desk print lists, morning outlook, monthly executive report (PDF).
- **Finance tools** in the Print portal: group reconciliation reviews (prepared and verified), commission entry.
- **Discrepancy checks** at every refresh (stays with no room charge, zero rates, and similar), reviewed in the Control Panel.

---
Aedn Analytics is free and open source under the GNU AGPL-3.0. Developed by Tyrone Whittingham · Aedn Technologies. OPERA is a trademark of Oracle; Aedn Analytics is independent and is not made, endorsed or supported by Oracle.

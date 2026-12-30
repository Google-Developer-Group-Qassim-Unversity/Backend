# Account expiry reminder (GDG-51)

Members who sign in with `<uni id>@qu.edu.sa` lose their GDG account when the university closes that
mailbox. This reminds them to connect a personal Google account first. It ships **off**: the switch is on
Admin's settings page (permission `settings.expiry_reminder`) and controls both the emails and the
Website's notice.

## What we know, and don't

Qassim University publishes no date or grace period for closing a graduate's mailbox, and the club isn't
told when a member graduates. It does have:

- the **university ID**, whose first two digits are the Hijri year of admission (`44...` = 1444);
- the **level** and "graduate" the member typed once, at onboarding. Levels go out of date.

So the rule is "last year or later", and no copy states a date.

## The rule

`app/services/expiry_reminders.py`:

- **Near graduation**: their eighth semester or later by their ID, or they said level 8+ or graduated.
  Five-year degrees hear about it a year early.
- **Only a university sign-in**: Clerk's primary email is `<uni id>@qu.edu.sa`, with no Apple account, no
  personal Google account and no personal address they proved. Clerk is asked before every run, so
  connecting an account stops the emails.
- **At most three emails, 120 days apart**, about one a semester. `expiry_reminders` has one row per member
  and number, unique, written before the send.
- **Once a day**, between 16:00 and 22:00 in Riyadh, at most 100 emails, so the first round takes days.
- They go to the personal address the member gave the club, else to the university one. They show in Admin's
  mail page as sent by whoever turned the switch on. On staging that person gets every copy.

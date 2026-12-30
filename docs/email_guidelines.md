# Email guidelines

How to write and send email from this backend. Read this before adding a new email or changing the
wording of one. The code is in `emails/`; useSend queues, delivers and stores what we send.

## Pick a category first

The category decides the wording, the sender and whether people can unsubscribe. If an email seems to
fit two, split it into two emails.

| Category | What it is | Examples | Unsubscribe |
|---|---|---|---|
| **Account** | A change to the person's own access or membership, or an invite | Invite, added to an organization, role changed | No |
| **Activity** | Someone involved the person in a piece of work | Added as a contributor | Optional |
| **Update** | News about something they are connected to | Their use case was published | **Required** |
| **Newsletter** | The same message to many people | Announcements, event round-ups | **Required** |

- **Update** emails can't be sent yet: unsubscribing has to be built first (see
  [Unsubscribing](#unsubscribing)).
- **Newsletters** never go through `emails/`. Use a useSend campaign, which handles its own contact list
  and unsubscribes, and send only to people who signed up.

## Templates

Each email is a class in `emails/messages.py`, with one complete HTML file and one text file in
`emails/templates/emails/`. The class's fields are the values its template needs.

| Category | Class | Template | Subject |
|---|---|---|---|
| Account | `OrganizationAddedEmail` | `organization_added` | Asha Rao added you to Open Budgets India |
| Account | `OrganizationRoleChangedEmail` | `organization_role_changed` | Your role in Open Budgets India is now editor |
| Account | `OrganizationInviteEmail` | `organization_invite` | Asha Rao invited you to join Open Budgets India |
| Activity | `ContributorAddedEmail` | `contributor_added` | Asha Rao added you as a contributor to Flood relief in Assam |
| Update | `ItemPublishedEmail` (don't send yet) | `item_published` | Flood relief in Assam is now published |
| Newsletter | None | `emails/campaigns/newsletter.html` | Written for each issue |

```python
EmailSender().send_after_commit(
    OrganizationAddedEmail(
        to=user.email,
        actor_name=actor.full_name,
        organization_name=organization.name,
        role_name=role.name,
        organization_url=url,
    )
)
```

The newsletter file is the HTML for a useSend campaign, passed as `html` to useSend's campaign API. Replace
everything in square brackets, including the postal address. `CheckEmail` (template
`test`) is only for `send_test_email`.

## Rules for every email

**Subject**
- Say what happened, and name the person or item: "Asha added you to Open Budgets India", not
  "Important update".
- Aim for 50 characters or fewer, so phones don't cut it off. Titles can be long, so put the important
  words first.
- Never mislead. No "Re:" or "Fwd:" unless it is one, no all capitals, no false urgency.

**Body**
- Put the main point in the first sentence.
- Then say who did it, and what the person can do next.
- Don't add "on CivicDataSpace": the logo and sender already say it. Use the space for something helpful.
  Invites are the exception, as the person may not know us.
- One topic and at most one button. Name the button after its action: "Open organization", not
  "Click here".
- Use plain, short sentences. Write "you", not "the user".
- Link only to pages the person can open. Never link to a draft they may not have access to.

**Footer**
- Say why they got it: "You're getting this because Asha added you to Open Budgets India."
- Include the contact address, `info@civicdatalab.in`, here or in a help line in the body, not both.

**Safety**
- Never include passwords, access tokens or other people's email addresses. Signed invite links are the
  one exception, and they must expire.
- One recipient per email. Never put several people in To or Cc.

## Extra rules by category

### Account
- No promotion at all, not even one line. It can turn the whole email into marketing (see
  [Why these rules](#why-these-rules)).
- For an invite, also say who sent it, when the link expires, and: "If you weren't expecting this, you
  can ignore it."

### Activity
- Name the item and its type: "the use case *Flood relief in Assam*".
- Email only the people newly added, never everyone on the list, and never the person who made the change.

### Update
- Only send it if the person would want to know today.
- Send it once, when the status changes, not on every save.
- Show the unsubscribe link in the footer.

### Newsletter
- Use a different sender address from the other categories, ideally on its own subdomain, so that spam
  complaints about newsletters don't hurt invites.
- Include CivicDataLab's postal address and a visible unsubscribe link.

## Unsubscribing

**Not built yet.** What it must do before the first Update email is sent:

- **One link, no login.** The link is signed, so nobody can unsubscribe someone else.
- **Opening the link must not unsubscribe on its own.** Email scanners open links automatically, so the
  page asks for one click to confirm.
- **Support one-click unsubscribe** with the `List-Unsubscribe` and `List-Unsubscribe-Post` headers. Mail
  apps then send a POST request, which must take effect without a confirmation page.
- **Take effect immediately,** and only for Update emails. Account emails still arrive.

Don't use useSend's suppression list for this. It blocks every email to that address, including invites.

## Sending limit

Our useSend sends at most **20 emails a second**, shared by everything that uses it.

- useSend queues what we hand over, so we don't wait or slow down in our code. An email that Amazon SES
  refuses for going too fast is marked failed in useSend and is not queued again.
- `EmailSender` sends one email at a time, inside the user's request. That suits a handful of people, such
  as the contributors just added to a use case.
- **Never loop over a large group**, such as all members or all users. It would hold up the request and use
  up the limit. Use a useSend campaign.

## Adding an email

1. Pick its category from the table above.
2. Copy the closest existing template's `.html` and `.txt` in `emails/templates/emails/` to `<name>.html` and `<name>.txt`, then
   change the content. Each file is complete: there is no shared base template.
3. Add a class to `emails/messages.py` with its `category`, `template` and `subject`, and a field for each
   value the template needs. Subclass `OrganizationEmail` or `ItemEmail` if it fits, else `BaseEmail`.
   Update emails need an `unsubscribe_url` field.
4. Send it with `EmailSender().send_after_commit(...)`. Pass several emails at once to send them over one
   connection.
5. Add it to `SAMPLES` in `tests/test_emails.py`, and test who receives it and who doesn't.
6. Look at it on desktop and mobile, and with images turned off.

For the HTML file, use tables and inline styles, because many mail apps ignore anything newer. Every
image needs `alt` text and a fixed public `https://` address, not `{{ site_url }}`: that can be localhost, and
it shows as broken when you open the file directly. For the text file, keep `{% autoescape off %}` around everything, or `R&D`
arrives as `R&amp;D`. Never use `|safe` or turn escaping off in the HTML file: names and titles are
typed by users.

`tests/test_emails.py` fails if a template isn't a complete page or has no text version.

### Example

An Account email, as text:

```
Subject: Asha added you to Open Budgets India

Asha Rao added you to Open Budgets India.

Your role is editor. You can now find the organization's datasets, use cases and other work in
your dashboard. What you can change there depends on your role.

Open organization: https://civicdataspace.in/...

Need help, or weren't expecting this?
Write to info@civicdatalab.in and we'll sort it out.

--
You're getting this because Asha Rao added you to Open Budgets India.
Sent by CivicDataSpace
```

## Checklist

- [ ] It fits one category, with nothing promotional in Account or Activity emails
- [ ] The subject says what happened
- [ ] The first sentence makes sense on its own
- [ ] At most one button, and the person can open the page it leads to
- [ ] The footer says why they got it
- [ ] HTML and text versions say the same thing
- [ ] Update and Newsletter: unsubscribing works

## Why these rules

The categories and most of the writing advice are our own choices. These parts come from outside:

- **[Google's sender guidelines](https://support.google.com/a/answer/81126)** ask senders to:
  - keep different kinds of content out of the same message, and use one From address per category;
  - keep subjects accurate;
  - keep the spam rate below 0.1%, and never let it reach 0.3%;
  - set up SPF, DKIM and DMARC;
  - support one-click unsubscribe for marketing and subscribed messages, if they send more than 5,000
    messages a day to Gmail. Follow it whatever our volume.
- **US law (CAN-SPAM)** treats a notice about a change in someone's membership or account status as
  [transactional](https://www.law.cornell.edu/uscode/text/15/7702). An email that mixes this with
  promotion can [count as commercial](https://www.law.cornell.edu/cfr/text/16/316.3), depending on its
  subject and what comes first. Commercial email
  [needs](https://www.law.cornell.edu/uscode/text/15/7704) an unsubscribe option, honoured within 10
  business days, and a postal address.

This is not legal advice. Indian and EU rules have not been checked, so ask the legal team

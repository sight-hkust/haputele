# Cutover comms: what people are told

Messages for the cutover to the new sign-in ([`ory-cutover.md`](ory-cutover.md); plan §6, risk 5: everyone starts over). Each is short and plain, because many health workers don't use computers much.

**Translate them into Sinhala and Tamil by people, not by machine,** and have a native speaker check each one before it goes out. Send them through the channels each clinic already uses.

Fill in before sending:
- `<date>` and `<start>`–`<end>`: the cutover day and the window (runbook step 1.7).
- `<site>`: the site's address, `https://<domain>`.
- `<contact>`: who people ask for help, with a phone number.

If nobody has used HapuTele yet, leave out the lines about old usernames and passwords.

| Message | To | When | Sent by |
|---|---|---|---|
| 1 | Staff and doctors | A week before | Owner |
| 2 | Staff and doctors | Cutover day: at the start and the end of the window | Owner |
| 3 | Admins | A week before, and again on cutover day | Owner |
| 4 | Doctors | Cutover day, before the admins invite them | Admins |

---

## 1. Staff and doctors, a week before

> **HapuTele is changing how you sign in**
>
> On `<date>`, HapuTele gets a new sign-in. Your old username and password stop working that day.
>
> - You will get a **new account**. Your admin makes it for you.
> - You will sign in with your **email address**, not your username.
> - You will choose your own password with a **setup code**: 6 numbers.
>
> Your admin gives you the setup code in person, or sends it to your email.
>
> **No email address?** That's fine. Your admin gives you a sign-in address that ends in `@haputele.local`. It only signs you in; no mail goes there.
>
> **Doctors:** you will get an email inviting you to join HapuTele again.
>
> Questions? `<contact>`

## 2. Cutover day

**At the start of the window:**

> **HapuTele is changing today**
>
> HapuTele is closed from `<start>` to `<end>` today. Please don't use it during that time.
>
> After `<end>`, your old username and password don't work. Wait for your admin to give you a setup code.

**At the end of the window:**

> **The new HapuTele sign-in is ready**
>
> When your admin gives you your setup code:
> 1. Open the setup link from your admin, or from the email.
> 2. Type the 6-number code.
> 3. Choose a password: at least 10 characters. Don't use your email address or a common password.
> 4. Sign in at `<site>/login` with your email address and your new password.
>
> The code works once, for 24 hours. If it stops working, ask your admin for a new one.
>
> **Forgot your password later?**
> - With a working email: on the sign-in page, choose "Forgot your password? Reset it". A code comes by email. It works for 15 minutes.
> - Without email: ask your admin for a new setup code.
>
> On a shared computer, sign out when you finish.
>
> Questions? `<contact>`

## 3. Admins: recreating accounts

> **After the switch: making everyone's new account**
>
> Nobody's old account carries over. You make a new account for each person you manage. Before `<date>`, list each person's name, role and email address, or "no email".
>
> **Health workers**
> 1. Go to **Health workers** and choose **Add health worker**.
> 2. Type their email address.
>    No email? Use a placeholder: their name, then `@haputele.local`. For example `kamala.perera@haputele.local`. Use a different one for each person. Nothing is ever sent there.
> 3. You get a **setup code** and a **setup page link**. You see them only once.
> 4. Give both to the person, in person. If they have a real email address, you can tick **Email the setup code to …** instead.
> 5. They open the link, type the code and choose a password.
>
> **Doctors**
> 1. Go to **Doctors** and choose **Create doctor**.
> 2. Choose **Invite by email** and type the doctor's email. They fill in their own profile and choose a password.
> 3. When their profile arrives, check it and choose **Approve**. They can sign in after that.
>
> If you already have all of a doctor's details, you can choose **Create manually** instead. Then the doctor gets a setup code like a health worker.
>
> **Admins** (for the sys-admin): add them from **Accounts**. An admin's setup code is never emailed. Give it in person.
>
> **If a code is lost or too old** (codes work for 24 hours): open the account and choose **Reset password**. You get a new code. For a doctor, choose **Issue a new setup code** or **Email a new setup code**.
>
> **Good to know**
> - Give codes in person. Don't post them in group chats.
> - An email address from a public provider (Gmail and the like): check it with the person. Whoever owns that address can reset the password.
> - Don't set up everyone at one clinic in the same minute. If someone sees "Something went wrong. Try again.", wait one minute, then try again.
> - Someone with a `@haputele.local` address can't reset their own password. If they forget it, use **Reset password**.

## 4. Doctors: invited again

> **Please join HapuTele again**
>
> HapuTele has a new sign-in, and your old account no longer works. Your admin will invite you again.
>
> 1. Look for an email from HapuTele with a link. The link works for 3 days.
> 2. Open it and fill in your details again: SLMC registration, qualifications, institute and your prescription stamp.
> 3. Choose a password: at least 10 characters.
> 4. An admin checks your details. You can sign in once they approve you.
>
> Sign in at `<site>/login` with **your email address** and your password.
>
> Your admin may make your account for you instead. Then you get a setup code and a link, by email or from the admin in person. Open the link, type the code and choose a password.
>
> Questions? `<contact>`

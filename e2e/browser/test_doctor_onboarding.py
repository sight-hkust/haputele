"""A new doctor, invited by email (plan §3.3): the invite, the onboarding
form, a password with the setup code it returns, sign-in refused while the
profile awaits approval, then the admin's approval and a sign-in that works.
"""
from __future__ import annotations

import re

from playwright.sync_api import Page, expect

from people import png
from screens import (
    choose_password,
    confirm_password,
    enter_setup_code,
    heading,
    home,
    sign_in,
    sign_in_from_start,
)
from stack import address, password


def test_invited_doctor_onboards_and_signs_in_once_approved(admin, page: Page, another_browser,
                                                            mail):
    sign_in_from_start(page, admin.email, admin.password)
    expect(page).to_have_url(home("admin"))

    # The admin invites the doctor by email.
    email = address("doctor")
    page.get_by_role("link", name="Create doctor").first.click()
    page.get_by_label("Doctor’s email").fill(email)
    page.get_by_label("Family name (optional)").fill("Fernando")
    page.get_by_role("button", name="Send invite").click()
    expect(page).to_have_url(home("admin"))
    expect(page.get_by_role("heading", name=email)).to_be_visible()

    # The doctor opens the link in the mail and fills in their profile.
    invite = mail.wait_for(email)["Text"]
    link = re.search(r"\S*/doctor-onboarding/[\w-]+", invite)
    assert link, invite
    doctor = another_browser()
    doctor.goto(link.group(0))
    expect(heading(doctor, "Welcome, Dr. Fernando.")).to_be_visible()
    expect(doctor.get_by_text(email)).to_be_visible()
    doctor.get_by_label("Given name").fill("Anika")
    doctor.get_by_label("Contact number").fill("+94 77 555 0101")
    doctor.get_by_label("SLMC registration number").fill("SLMC-12345")
    doctor.get_by_label("Institute name").fill("E2E Clinic")
    doctor.get_by_label("Qualifications").fill("MBBS")
    doctor.get_by_label("Practitioner address").fill("1 Test Road, Colombo 03")
    with doctor.expect_file_chooser() as chooser:
        doctor.get_by_role("button", name=re.compile("Upload rubber stamp")).click()
    chooser.value.set_files({"name": "stamp.png", "mimeType": "image/png", "buffer": png()})
    doctor.get_by_role("dialog", name="Edit rubber stamp").get_by_role("button", name="Apply").click()
    expect(doctor.get_by_text("Stamp captured")).to_be_visible()
    doctor.get_by_role("button", name="Submit for review").click()

    # Submitted: they choose a password with the code the page holds…
    expect(heading(doctor, "Submitted for review.")).to_be_visible()
    doctor.get_by_role("link", name="Choose your password").click()
    enter_setup_code(doctor)
    secret = password()
    choose_password(doctor, secret)
    doctor.get_by_role("link", name="Continue to sign in").click()
    confirm_password(doctor, email, secret)
    # …but can't sign in until an admin approves the profile.
    expect(heading(doctor, "Waiting for approval")).to_be_visible()
    expect(doctor).to_have_url(re.compile(r"/login\?error=account_pending_approval"))
    assert doctor.request.get("/api/auth/me").status == 401

    # The admin approves it from the doctor's page.
    page.reload()
    page.get_by_role("button", name=re.compile("^Awaiting approval")).click()
    page.get_by_role("link", name=re.compile(re.escape(email))).click()
    expect(page.get_by_text("Awaiting your approval")).to_be_visible()
    page.get_by_role("button", name="Approve").click()
    expect(page.get_by_text("Awaiting your approval")).to_be_hidden()
    expect(page.get_by_text(re.compile(r"^Approved "))).to_be_visible()

    # Now signing in works. The refusal ended the Kratos and Hydra
    # sessions behind it, so the password is asked again.
    doctor.get_by_role("button", name="Sign in again").click()
    sign_in(doctor, email, secret)
    expect(doctor).to_have_url(home("doctor"))
    assert doctor.request.get("/api/auth/me").json()["role"] == "doctor"

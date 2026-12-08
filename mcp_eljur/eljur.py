from playwright.sync_api import sync_playwright
from playwright.sync_api import Page
from playwright.sync_api import Browser
from playwright.sync_api import BrowserContext
from playwright.sync_api import expect
from playwright.sync_api import Locator

import os
from pathlib import Path
from threading import Lock
from dataclasses import dataclass

from datetime import date
import json

HEADLESS = True
URL = "http://cpm.eljur.ru/"

CREDENTIALS_PATH = Path(__file__).resolve().parent.parent / ".eljur-secrets" / "credentials.json"
SESSION_PATH = Path(__file__).resolve().parent.parent / ".eljur-session" / "session.json"
SESSION_LOCK = Lock()

class InvalidCredentialsError(Exception):
    pass

@dataclass
class SubjectMarks:
    name: str
    marks: list[str]
    marks_description: list[str]

def _setup_page(context: BrowserContext) -> Page:
    page = context.new_page()
    page.goto(URL, wait_until="domcontentloaded")
    return page

def _login(page: Page) -> None:
    with CREDENTIALS_PATH.open(encoding="utf-8") as file:
        credentials = json.load(file)

    login_field = page.get_by_role("textbox", name="Логин")
    password_field = page.get_by_role("textbox", name="Пароль")

    login_field.fill(credentials['login'])
    password_field.fill(credentials['password'])

    btn = page.get_by_role("button", name="Войти")
    btn.click()

def _ensure_logged_in(page: Page) -> None:
    login_field = page.get_by_role("textbox", name="Логин")
    signed_in = page.get_by_role("link", name="Учёба")
    login_field.or_(signed_in).first.wait_for(state="visible")

    if not login_field.is_visible():
        return

    login_error = page.get_by_text(
        "Неверный логин или пароль", exact=True
    ).filter(visible=True).first

    _login(page)
    signed_in.filter(visible=True).or_(login_error).first.wait_for(state="visible")

    if login_error.is_visible():
        raise InvalidCredentialsError(
            "ЭлЖур отклонил вход. Проверьте логин и пароль "
            "в .eljur-secrets/credentials.json."
        )

    SESSION_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = SESSION_PATH.with_suffix(".tmp")
    page.context.storage_state(path=temporary_path)
    temporary_path.replace(SESSION_PATH)

def _get_current_week_homework(page: Page) -> list[str]:
    res: list[str] = []

    days = page.locator('.dnevnik-day')
    expect(days).to_have_count(6)
    days = days.all()
    for day in days:
        day_name = day.locator('.dnevnik-day__title').text_content()
        lessons = day.locator('.dnevnik-lesson').all()
        for lesson in lessons:
            lesson_name = lesson.locator('.js-rt_licey-dnevnik-subject').text_content()
            homework = lesson.locator('.dnevnik-lesson__task').all_text_contents()

            res.append(f'{day_name}, {lesson_name}: {homework}')

    return res

def get_homework(current_week_only: bool) -> list[str]:
    with SESSION_LOCK, sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=HEADLESS)
        saved_state = SESSION_PATH if SESSION_PATH.is_file() else None
        context = browser.new_context(storage_state=saved_state)

        try:
            page = _setup_page(context)
            _ensure_logged_in(page)

            res: list[str] = []
            current_week_homework = _get_current_week_homework(page)
            res.extend(current_week_homework)

            if not current_week_only:
                btn = page.locator('a[href*="week.-1"]').nth(0)
                btn.click()
                page.get_by_text("следующая неделя", exact=True).nth(0).wait_for(state="visible")
                next_week_homework = _get_current_week_homework(page)
                res.extend(next_week_homework)

            return res
        finally:
            context.close()
            browser.close()

def _get_subject_marks(page: Page, subject: Locator) -> SubjectMarks:
    subject.click()

    res: SubjectMarks = SubjectMarks('name', [], [])
    res.name = subject.text_content()
    marks = page.locator(f'div.mark_date[name="{subject.text_content()}"]').all()

    res.marks = []
    for mark in marks:
        res.marks.append(mark.text_content())

    res.marks_description = []
    desc = page.locator('#g0_comments').locator('p').all()
    for i in desc:
        res.marks_description.append(i.text_content())

    return res
    

def get_marks() -> list[SubjectMarks]:
    with SESSION_LOCK, sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=HEADLESS)
        saved_state = SESSION_PATH if SESSION_PATH.is_file() else None
        context = browser.new_context(storage_state=saved_state)

        try:
            page = _setup_page(context)
            _ensure_logged_in(page)
            link = page.get_by_text("Успеваемость", exact=True).filter(visible=True)
            link.click()

            loaded = page.locator('#g0_header')
            loaded.first.wait_for(state='visible')

            res: list[SubjectMarks] = []
            
            subjects = page.locator('#g0_fio').locator('div').all()
            for subject in subjects:
                res.append(_get_subject_marks(page, subject))
            
            return res
        finally:
            context.close()
            browser.close()

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from playwright.sync_api import (
    Browser,
    BrowserContext,
    ElementHandle,
    Error,
    Locator,
    Page,
    StorageState,
    TimeoutError,
    sync_playwright,
)

HEADLESS = True
URL = "https://cpm.eljur.ru/"

CREDENTIALS_PATH = Path(__file__).resolve().parent.parent / ".eljur-secrets" / "credentials.json"
SESSION_PATH = Path(__file__).resolve().parent.parent / ".eljur-session" / "session.json"
SESSION_LOCK = Lock()
LOGGER = logging.getLogger(__name__)
COMMENT_TIMEOUT_MS = 1500
FIRST_ROWS_TIMEOUT_MS = 800
DIARY_DAY_SELECTOR = ".dnevnik-day"
NEXT_WEEK_LABEL = "следующая неделя"
SUBJECT_SELECTOR = "#g0_fio > .cell[name]"
MARK_CELL_SELECTOR = "#g0_marks > .cells_marks > .cell > .cell-data"


class InvalidCredentialsError(Exception):
    pass

@dataclass
class SubjectMarks:
    name: str
    marks: list[str]
    marks_description: list[str]


def _is_name_value_pair(value: object) -> bool:
    return isinstance(value, dict) and all(
        isinstance(value.get(key), str) for key in ("name", "value")
    )


def _load_storage_state() -> StorageState | None:
    try:
        state = json.loads(SESSION_PATH.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None

    if not isinstance(state, dict):
        return None
    cookies = state.get("cookies")
    origins = state.get("origins")
    if not isinstance(cookies, list) or not all(map(_is_name_value_pair, cookies)):
        return None
    if not isinstance(origins, list) or not all(
        isinstance(origin, dict)
        and isinstance(origin.get("origin"), str)
        and isinstance(origin.get("localStorage"), list)
        and all(map(_is_name_value_pair, origin["localStorage"]))
        for origin in origins
    ):
        return None

    return state


def _new_context(browser: Browser) -> BrowserContext:
    state = _load_storage_state()
    if state is not None:
        try:
            return browser.new_context(storage_state=state)
        except TimeoutError:
            raise
        except Error as error:
            # Playwright labels both protocol validation and restoration errors.
            detail = error.message.removeprefix("Browser.new_context: ")
            if error.name == "TargetClosedError" or not detail.startswith(
                ("storageState.", "Error setting storage state:")
            ):
                raise
    return browser.new_context()


def _save_storage_state(context: BrowserContext) -> None:
    state = context.storage_state()
    temporary_path = None
    try:
        SESSION_PATH.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=SESSION_PATH.parent, suffix=".tmp", delete=False
        ) as file:
            temporary_path = Path(file.name)
            json.dump(state, file)
        temporary_path.replace(SESSION_PATH)
    except OSError:
        LOGGER.warning("Не удалось сохранить кэш сессии ЭлЖура.")
        if temporary_path is not None:
            with suppress(OSError):
                temporary_path.unlink()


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

    _save_storage_state(page.context)


@contextmanager
def _eljur_page() -> Iterator[Page]:
    with SESSION_LOCK, sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=HEADLESS)
        try:
            context = _new_context(browser)
            try:
                page = _setup_page(context)
                _ensure_logged_in(page)
                yield page
            finally:
                context.close()
        finally:
            browser.close()


def _get_current_week_homework(page: Page) -> list[str]:
    res: list[str] = []

    for day in page.locator(DIARY_DAY_SELECTOR).all():
        day_name = day.locator('.dnevnik-day__title').text_content()
        lessons = day.locator('.dnevnik-lesson').all()
        for lesson in lessons:
            lesson_name = lesson.locator('.js-rt_licey-dnevnik-subject').text_content()
            homework = lesson.locator('.dnevnik-lesson__task').all_text_contents()

            res.append(f'{day_name}, {lesson_name}: {homework}')

    return res

def _wait_for_rows(
    page: Page, markers: str, *rows: str, anchor: ElementHandle | None = None
) -> None:
    ready = """
        ({markers, rows, anchor, allowEmpty}) => {
            const nodes = [...document.querySelectorAll(markers)];
            if (anchor?.isConnected) nodes.push(anchor);
            const busy = nodes.some(node =>
                node.closest('[aria-busy="true"]') || node.querySelector('[aria-busy="true"]')
            );
            return !busy && (allowEmpty || rows.every(selector => document.querySelector(selector)));
        }
    """
    conditions = {"markers": markers, "rows": rows, "anchor": anchor, "allowEmpty": False}
    try:
        page.wait_for_function(ready, arg=conditions, timeout=FIRST_ROWS_TIMEOUT_MS).dispose()
    except TimeoutError:
        # Empty views can have no data rows. Honor an explicit loading state when present.
        conditions["allowEmpty"] = True
        page.wait_for_function(ready, arg=conditions).dispose()


def _open_next_week(page: Page, next_week: Locator) -> ElementHandle | None:
    next_week.evaluate(
        r"""
        (link, {daySelector, label}) => {
            const readDays = () => [...document.querySelectorAll(daySelector)];
            const readLabels = () => [...document.body.querySelectorAll('*')].filter(node =>
                node.textContent.trim().replace(/\s+/g, ' ') === label
                && node.checkVisibility({checkVisibilityCSS: true})
                && node.getClientRects().length
            ).reverse();
            const days = readDays();
            const contents = days.map(day => day.textContent);
            const labels = new Set(readLabels());
            const href = link.getAttribute('href');
            const url = location.href;
            globalThis[Symbol.for('mcp_eljur.diaryTransition')] = () => {
                const current = readDays();
                if (days.length || current.length) {
                    return current.length !== days.length || current.some(
                        (day, index) => day !== days[index] || day.textContent !== contents[index]
                    );
                }
                const newLabel = readLabels().find(node => !labels.has(node));
                return newLabel ?? (
                    !link.isConnected || link.getAttribute('href') !== href || location.href !== url
                );
            };
        }
        """,
        {"daySelector": DIARY_DAY_SELECTOR, "label": NEXT_WEEK_LABEL},
    )
    try:
        next_week.click()
        transition = page.wait_for_function(
            """() => globalThis[Symbol.for('mcp_eljur.diaryTransition')]?.() ?? true"""
        )
        new_label = transition.as_element()
        if new_label is None:
            transition.dispose()
        return new_label
    finally:
        with suppress(Error):
            page.evaluate("() => delete globalThis[Symbol.for('mcp_eljur.diaryTransition')]")


def get_homework(current_week_only: bool) -> list[str]:
    with _eljur_page() as page:
        next_week_selector = 'a[href*="week.-1"]'
        next_week = page.locator(next_week_selector).first
        day = page.locator(DIARY_DAY_SELECTOR).filter(visible=True).first
        day.or_(next_week.filter(visible=True)).first.wait_for(state="visible")
        diary_markers = f"{DIARY_DAY_SELECTOR}, {next_week_selector}"
        _wait_for_rows(page, diary_markers, DIARY_DAY_SELECTOR)
        res = _get_current_week_homework(page)

        if not current_week_only:
            next_week_label = page.get_by_text(NEXT_WEEK_LABEL, exact=True).filter(visible=True).first
            anchor = _open_next_week(page, next_week) or next_week_label.element_handle()
            try:
                _wait_for_rows(page, diary_markers, DIARY_DAY_SELECTOR, anchor=anchor)
            finally:
                anchor.dispose()
            res.extend(_get_current_week_homework(page))

        return res

_OBSERVE_SUBJECT_COMMENTS = """
subject => {
    const findPanel = () => document.querySelector('#g0_comments');
    let clicked = false;
    let untouched = new Set();
    let sawBusy = false;

    const observer = new MutationObserver(records => {
        const panel = findPanel();
        if (!panel) return;
        for (const record of records) {
            if (record.type === 'attributes') {
                if (record.target === panel && record.oldValue === 'true') sawBusy = true;
                continue;
            }
            if (!panel.contains(record.target)) continue;
            for (const paragraph of untouched) {
                if (paragraph.contains(record.target)
                    || Array.from(record.addedNodes).some(node => node.contains(paragraph))) {
                    untouched.delete(paragraph);
                }
            }
        }
    });

    function start(event) {
        if (!subject.contains(event.target)) return;
        window.removeEventListener('click', start, true);
        clicked = true;
        untouched = new Set(findPanel()?.querySelectorAll('p') ?? []);
        observer.observe(document.documentElement, {
            subtree: true, childList: true, characterData: true,
            attributes: true, attributeOldValue: true, attributeFilter: ['aria-busy'],
        });
    }

    window.addEventListener('click', start, true);
    return {
        read() {
            const panel = findPanel();
            if (!clicked || !panel || panel.closest('[aria-busy="true"]')) return null;

            const paragraphs = Array.from(panel.querySelectorAll('p'));
            const fresh = paragraphs.length && paragraphs.every(paragraph => !untouched.has(paragraph));
            if (!sawBusy && !fresh) return null;
            return { descriptions: paragraphs.map(paragraph => paragraph.textContent) };
        },
        dispose() {
            window.removeEventListener('click', start, true);
            observer.disconnect();
        },
    };
}
"""


def _get_subject_comments(page: Page, subject: Locator) -> list[str] | None:
    preselected = subject.evaluate("""
        subject => {
            if (subject.getAttribute('aria-selected') !== 'true') return null;
            const panel = document.querySelector('#g0_comments');
            if (!panel?.checkVisibility({checkVisibilityCSS: true})
                || panel.closest('[aria-busy="true"]')) return null;
            return [...panel.querySelectorAll('p')].map(paragraph => paragraph.textContent);
        }
    """)
    if preselected is not None:
        return preselected

    observation = subject.evaluate_handle(_OBSERVE_SUBJECT_COMMENTS)
    try:
        subject.click()
        try:
            result = page.wait_for_function(
                "observation => observation.read()",
                arg=observation,
                timeout=COMMENT_TIMEOUT_MS,
            )
        except TimeoutError:
            response = None
        else:
            try:
                response = result.json_value()
            finally:
                result.dispose()
    finally:
        try:
            observation.evaluate("observation => observation.dispose()")
        finally:
            observation.dispose()

    if response is None:
        LOGGER.warning(
            "ЭлЖур не подтвердил обновление комментариев. "
            "Неподтверждённые комментарии пропущены."
        )
        return None
    return response["descriptions"]


def _get_subject_marks(page: Page, subject: Locator, descriptions: list[str]) -> SubjectMarks:
    name = subject.get_attribute("name") or ""
    quoted_name = json.dumps(name, ensure_ascii=False)
    cells = page.locator(
        f"#g0_marks > .cells_marks > .cell[name={quoted_name}] > .cell-data"
    )
    values = [text.strip() for text in cells.all_text_contents()]
    marks = [value for value in values if value and value != "Н"]
    return SubjectMarks(name, marks, descriptions)


def get_marks() -> list[SubjectMarks]:
    with _eljur_page() as page:
        link = page.get_by_text("Успеваемость", exact=True).filter(visible=True)
        link.click()

        page.locator("#g0_header").wait_for(state="visible")
        page.locator("#g0_fio").wait_for(state="attached")
        page.locator("#g0_marks").wait_for(state="attached")
        _wait_for_rows(page, "#g0_header, #g0_fio, #g0_marks", SUBJECT_SELECTOR, MARK_CELL_SELECTOR)

        results: list[SubjectMarks] = []
        can_match_comments = True
        for subject in page.locator(SUBJECT_SELECTOR).all():
            if can_match_comments:
                descriptions = _get_subject_comments(page, subject)
                can_match_comments = descriptions is not None
            else:
                # The previous click may still update the shared panel.
                subject.click()
                descriptions = None
            results.append(_get_subject_marks(page, subject, descriptions or []))
        return results

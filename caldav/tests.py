from django.test import TestCase
from django.contrib.auth.models import User
from caldav.models import CalendarEvent
from caldav.storage import Collection, Storage, serialize_event_to_ical, parse_ical_event
from employees.models import Employee, TaskBoard, TaskList, Task
from unittest.mock import Mock
from datetime import datetime, date, timedelta
import uuid
import pytz
import vobject


class StorageCollectionTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testuser', password='password')
        self.storage = Mock()
        self.collection = Collection(
            self.storage, "testuser/default", user=self.user, tag="VCALENDAR"
        )
        self.utc = pytz.UTC

    def _create_ical(self, uid, summary, start, end, description='', alarm_minutes=None):
        cal = vobject.iCalendar()
        cal.add('vevent')
        vevent = cal.vevent
        vevent.add('uid').value = uid
        vevent.add('summary').value = summary
        vevent.add('dtstart').value = start
        vevent.add('dtend').value = end
        vevent.add('description').value = description
        if alarm_minutes:
            valarm = vevent.add('valarm')
            valarm.add('action').value = 'DISPLAY'
            valarm.add('description').value = summary
            valarm.add('trigger').value = timedelta(minutes=-alarm_minutes)
        return cal.serialize()

    def _make_item(self, ical_text, href=None):
        from radicale import item as radicale_item
        return radicale_item.Item(
            collection_path="testuser/default",
            href=href,
            text=ical_text,
        )

    def test_upload_creates_event(self):
        uid = str(uuid.uuid4())
        start = self.utc.localize(datetime(2024, 1, 1, 10))
        end = self.utc.localize(datetime(2024, 1, 1, 11))
        ical_text = self._create_ical(uid, 'New Event', start, end, 'A new event.')
        item = self._make_item(ical_text, href=f"{uid}.ics")

        new_item = self.collection.upload(f"{uid}.ics", item)

        self.assertEqual(CalendarEvent.objects.count(), 1)
        event = CalendarEvent.objects.first()
        self.assertEqual(event.uid, uid)
        self.assertEqual(event.title, 'New Event')
        self.assertIsNotNone(new_item)

    def test_upload_updates_event(self):
        uid = str(uuid.uuid4())
        start1 = self.utc.localize(datetime(2024, 1, 1, 10))
        end1 = self.utc.localize(datetime(2024, 1, 1, 11))
        ical1 = self._create_ical(uid, 'Original', start1, end1)
        self.collection.upload(f"{uid}.ics", self._make_item(ical1, f"{uid}.ics"))
        self.assertEqual(CalendarEvent.objects.count(), 1)

        start2 = self.utc.localize(datetime(2024, 1, 1, 12))
        end2 = self.utc.localize(datetime(2024, 1, 1, 13))
        ical2 = self._create_ical(uid, 'Updated', start2, end2)
        new_item = self.collection.upload(f"{uid}.ics", self._make_item(ical2, f"{uid}.ics"))

        self.assertEqual(CalendarEvent.objects.count(), 1)
        event = CalendarEvent.objects.get(uid=uid)
        self.assertEqual(event.title, 'Updated')
        self.assertEqual(event.start_date, start2)
        self.assertIsNotNone(new_item)

    def test_upload_parses_alarm(self):
        uid = str(uuid.uuid4())
        start = self.utc.localize(datetime(2024, 1, 1, 10))
        end = self.utc.localize(datetime(2024, 1, 1, 11))
        ical = self._create_ical(uid, 'Alarm Event', start, end, alarm_minutes=15)
        self.collection.upload(f"{uid}.ics", self._make_item(ical, f"{uid}.ics"))

        event = CalendarEvent.objects.get(uid=uid)
        self.assertEqual(event.alarm_minutes, 15)


class BidirectionalSyncTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='caluser', password='password')
        self.employee = Employee.objects.create(
            user=self.user, name='Cal User', email='cal@test.com', hire_date=date(2024, 1, 1)
        )
        self.board = TaskBoard.objects.create(employee=self.employee, name='Board')
        self.task_list = TaskList.objects.create(board=self.board, name='Pendiente', order=1)
        self.utc = pytz.UTC
        self.storage = Mock()
        self.collection = Collection(
            self.storage, "caluser/default", user=self.user, tag="VCALENDAR"
        )

    def _create_ical(self, uid, summary, start, end, description='', alarm_minutes=None):
        cal = vobject.iCalendar()
        cal.add('vevent')
        vevent = cal.vevent
        vevent.add('uid').value = uid
        vevent.add('summary').value = summary
        vevent.add('dtstart').value = start
        vevent.add('dtend').value = end
        vevent.add('description').value = description
        if alarm_minutes:
            valarm = vevent.add('valarm')
            valarm.add('action').value = 'DISPLAY'
            valarm.add('description').value = summary
            valarm.add('trigger').value = timedelta(minutes=-alarm_minutes)
        return cal.serialize()

    def _make_item(self, ical_text, href=None):
        from radicale import item as radicale_item
        return radicale_item.Item(
            collection_path="caluser/default",
            href=href,
            text=ical_text,
        )

    def test_reschedule_updates_task_due_date(self):
        """When a CalDAV client moves an event, the linked Task.due_date updates."""
        original_date = self.utc.localize(datetime(2024, 3, 1, 9, 0))
        task = Task.objects.create(
            list=self.task_list, assigned_to=self.employee,
            created_by=self.user, title='Review Report',
            order=1, due_date=original_date,
        )
        event = CalendarEvent.objects.get(task=task)
        self.assertEqual(event.start_date, original_date)

        new_date = self.utc.localize(datetime(2024, 3, 5, 14, 0))
        new_end = self.utc.localize(datetime(2024, 3, 5, 15, 0))
        ical = self._create_ical(event.uid, 'Review Report', new_date, new_end)
        self.collection.upload(f"{event.uid}.ics", self._make_item(ical, f"{event.uid}.ics"))

        task.refresh_from_db()
        self.assertEqual(task.due_date, new_date)
        event.refresh_from_db()
        self.assertEqual(event.start_date, new_date)

    def test_reschedule_no_loop(self):
        """Rescheduling should not cause duplicate events."""
        original_date = self.utc.localize(datetime(2024, 4, 1, 10, 0))
        task = Task.objects.create(
            list=self.task_list, assigned_to=self.employee,
            created_by=self.user, title='Team Meeting',
            order=1, due_date=original_date,
        )
        event = CalendarEvent.objects.get(task=task)

        new_date = self.utc.localize(datetime(2024, 4, 3, 16, 0))
        new_end = self.utc.localize(datetime(2024, 4, 3, 17, 0))
        ical = self._create_ical(event.uid, 'Team Meeting', new_date, new_end, alarm_minutes=10)
        self.collection.upload(f"{event.uid}.ics", self._make_item(ical, f"{event.uid}.ics"))

        self.assertEqual(CalendarEvent.objects.filter(task=task).count(), 1)
        event.refresh_from_db()
        self.assertEqual(event.start_date, new_date)
        self.assertEqual(event.alarm_minutes, 10)

    def test_unlinked_event_no_task_update(self):
        """PUT on an event without a linked task should not cause errors."""
        uid = str(uuid.uuid4())
        start = self.utc.localize(datetime(2024, 5, 1, 8, 0))
        end = self.utc.localize(datetime(2024, 5, 1, 9, 0))
        ical = self._create_ical(uid, 'Personal Event', start, end)
        self.collection.upload(f"{uid}.ics", self._make_item(ical, f"{uid}.ics"))

        event = CalendarEvent.objects.get(uid=uid)
        self.assertIsNone(event.task)
        self.assertEqual(event.start_date, start)

    def test_etag_changes_on_event_update(self):
        uid = str(uuid.uuid4())
        start1 = self.utc.localize(datetime(2024, 1, 1, 10))
        end1 = self.utc.localize(datetime(2024, 1, 1, 11))
        ical1 = self._create_ical(uid, 'Original', start1, end1)
        self.collection.upload(f"{uid}.ics", self._make_item(ical1, f"{uid}.ics"))
        etag1 = self.collection.etag

        import time
        time.sleep(0.01)

        # Update the event
        start2 = self.utc.localize(datetime(2024, 1, 1, 12))
        end2 = self.utc.localize(datetime(2024, 1, 1, 13))
        ical2 = self._create_ical(uid, 'Updated', start2, end2)
        self.collection.upload(f"{uid}.ics", self._make_item(ical2, f"{uid}.ics"))
        etag2 = self.collection.etag

        self.assertNotEqual(etag1, etag2)

    def test_preserves_x_moz_lastack_and_raw_ical(self):
        uid = str(uuid.uuid4())
        raw_text = (
            "BEGIN:VCALENDAR\r\n"
            "VERSION:2.0\r\n"
            "BEGIN:VEVENT\r\n"
            f"UID:{uid}\r\n"
            "SUMMARY:Alarma Descartada\r\n"
            "DTSTART:20260825T100000Z\r\n"
            "DTEND:20260825T110000Z\r\n"
            "X-MOZ-LASTACK:20260825T103000Z\r\n"
            "BEGIN:VALARM\r\n"
            "ACTION:DISPLAY\r\n"
            "TRIGGER:-PT15M\r\n"
            "X-MOZ-LASTACK:20260825T103000Z\r\n"
            "END:VALARM\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )
        item = self._make_item(raw_text, f"{uid}.ics")
        self.collection.upload(f"{uid}.ics", item)

        event = CalendarEvent.objects.get(uid=uid)
        self.assertIn("X-MOZ-LASTACK:20260825T103000Z", event.raw_ical)
        serialized = serialize_event_to_ical(event)
        self.assertIn("X-MOZ-LASTACK:20260825T103000Z", serialized)

    def test_deterministic_serialization_and_etag(self):
        """Legacy events without raw_ical must serialize with fixed dtstamp producing stable ETags."""
        import time
        from radicale.item import get_etag
        from caldav.storage import serialize_event_to_ical

        event = CalendarEvent.objects.create(
            user=self.user,
            title='Deterministic Test',
            start_date=self.utc.localize(datetime(2026, 8, 25, 10, 0)),
            end_date=self.utc.localize(datetime(2026, 8, 25, 11, 0)),
            raw_ical='',
        )
        ical1 = serialize_event_to_ical(event)
        etag1 = get_etag(ical1)

        time.sleep(0.1)
        ical2 = serialize_event_to_ical(event)
        etag2 = get_etag(ical2)

        self.assertEqual(ical1, ical2)
        self.assertEqual(etag1, etag2)


class ScriptNameMiddlewareTest(TestCase):
    """The WSGI wrapper must advertise the proxy mount prefix to Radicale so
    calendar-multiget hrefs carrying /caldav-server are not rejected."""

    def _capture_app(self):
        captured = {}

        def app(environ, start_response):
            captured['env'] = environ
            return []

        return app, captured

    def test_injects_x_script_name(self):
        from caldav.wsgi import with_script_name
        app, captured = self._capture_app()
        wrapped = with_script_name(app, '/caldav-server')
        wrapped({}, lambda *a: None)
        self.assertEqual(captured['env'].get('HTTP_X_SCRIPT_NAME'), '/caldav-server')

    def test_does_not_override_proxy_header(self):
        from caldav.wsgi import with_script_name
        app, captured = self._capture_app()
        wrapped = with_script_name(app, '/caldav-server')
        wrapped({'HTTP_X_SCRIPT_NAME': '/already-set'}, lambda *a: None)
        self.assertEqual(captured['env'].get('HTTP_X_SCRIPT_NAME'), '/already-set')

    def test_disabled_when_empty(self):
        from caldav.wsgi import with_script_name
        app, captured = self._capture_app()
        wrapped = with_script_name(app, '')
        self.assertIs(wrapped, app)  # no wrapping when prefix is empty


class OptimizeCalDAVTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='licitaciones', password='password')
        self.utc = pytz.UTC

    def test_upload_strips_method_header_rfc4791(self):
        """RFC 4791 §5.1: Collections must not store METHOD in items."""
        from radicale import item as radicale_item
        storage = Mock()
        col = Collection(storage, "licitaciones/default", user=self.user, tag="VCALENDAR")
        uid = str(uuid.uuid4())
        raw_text = (
            "BEGIN:VCALENDAR\r\n"
            "VERSION:2.0\r\n"
            "METHOD:PUBLISH\r\n"
            "BEGIN:VEVENT\r\n"
            f"UID:{uid}\r\n"
            "SUMMARY:Prueba RFC 4791\r\n"
            "DTSTART:20260921T150000Z\r\n"
            "DTEND:20260921T153000Z\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )
        item = radicale_item.Item(collection_path="licitaciones/default", href=f"{uid}.ics", text=raw_text)
        col.upload(f"{uid}.ics", item)

        event = CalendarEvent.objects.get(uid=uid)
        self.assertNotIn("METHOD:", event.raw_ical)
        self.assertNotIn("PUBLISH", event.raw_ical)

    def test_parse_ical_event_without_dtend_uses_duration_or_fallback(self):
        from caldav.storage import parse_ical_event
        raw = (
            "BEGIN:VCALENDAR\r\n"
            "VERSION:2.0\r\n"
            "BEGIN:VEVENT\r\n"
            "UID:no-dtend\r\n"
            "SUMMARY:Sin Dtend\r\n"
            "DTSTART:20260921T150000Z\r\n"
            "DURATION:PT45M\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )
        data = parse_ical_event(raw)
        self.assertEqual(data['uid'], 'no-dtend')
        self.assertIsNotNone(data['end_date'])
        self.assertEqual(data['end_date'] - data['start_date'], timedelta(minutes=45))

    def test_optimize_caldav_command(self):
        from django.core.management import call_command
        from io import StringIO

        # Event 1: empty raw_ical
        ev1 = CalendarEvent.objects.create(
            user=self.user,
            title='Vacio',
            start_date=self.utc.localize(datetime(2026, 9, 21, 10, 0)),
            end_date=self.utc.localize(datetime(2026, 9, 21, 11, 0)),
            uid='ev-vacio',
            raw_ical='',
        )
        # Event 2: contains METHOD:PUBLISH
        ev2 = CalendarEvent.objects.create(
            user=self.user,
            title='Con Publish',
            start_date=self.utc.localize(datetime(2026, 9, 21, 12, 0)),
            end_date=self.utc.localize(datetime(2026, 9, 21, 13, 0)),
            uid='ev-publish',
            raw_ical="BEGIN:VCALENDAR\r\nMETHOD:PUBLISH\r\nBEGIN:VEVENT\r\nUID:ev-publish\r\nEND:VEVENT\r\nEND:VCALENDAR",
        )

        out = StringIO()
        call_command('optimize_caldav', username='licitaciones', stdout=out)
        output = out.getvalue()
        self.assertIn("Optimización completada", output)
        self.assertIn("raw_ical generados/poblados: 1", output)
        self.assertIn("METHOD:PUBLISH limpiados: 1", output)

        ev1.refresh_from_db()
        self.assertTrue(bool(ev1.raw_ical))
        self.assertIn("UID:ev-vacio", ev1.raw_ical)

        ev2.refresh_from_db()
        self.assertNotIn("METHOD:", ev2.raw_ical)

    def test_upload_vtodo_does_not_raise_vevent_error(self):
        from radicale import item as radicale_item
        storage = Mock()
        col = Collection(storage, "licitaciones/default", user=self.user, tag="VCALENDAR")
        uid = "vtodo-test-123"
        raw_vtodo = (
            "BEGIN:VCALENDAR\r\n"
            "VERSION:2.0\r\n"
            "BEGIN:VTODO\r\n"
            f"UID:{uid}\r\n"
            "SUMMARY:Tarea Thunderbird\r\n"
            "DUE:20261030T150000Z\r\n"
            "END:VTODO\r\n"
            "END:VCALENDAR\r\n"
        )
        item = radicale_item.Item(collection_path="licitaciones/default", href=f"{uid}.ics", text=raw_vtodo)
        saved = col.upload(f"{uid}.ics", item)
        self.assertIsNotNone(saved)
        ev = CalendarEvent.objects.get(uid=uid)
        self.assertEqual(ev.title, "Tarea Thunderbird")

    def test_sync_returns_rfc6578_uri_token(self):
        CalendarEvent.objects.create(
            user=self.user,
            title='Sync Event',
            start_date=self.utc.localize(datetime(2026, 10, 30, 10, 0)),
            end_date=self.utc.localize(datetime(2026, 10, 30, 11, 0)),
            uid='sync-ev-1',
        )
        storage = Mock()
        col = Collection(storage, "licitaciones/default", user=self.user, tag="VCALENDAR")
        token, hrefs = col.sync("")
        self.assertTrue(token.startswith("http://radicale.org/ns/sync/"))
        self.assertEqual(hrefs, ["sync-ev-1.ics"])
        token2, hrefs2 = col.sync(token)
        self.assertEqual(token2, token)
        self.assertEqual(hrefs2, [])

    def test_moz_alarm_dismiss_with_stale_etag_merges_without_412(self):
        import base64
        import io
        from caldav.wsgi import application

        server_ical = (
            "BEGIN:VCALENDAR\r\n"
            "VERSION:2.0\r\n"
            "PRODID:-//Ushay Intelligence//Agenda SERCOP//ES\r\n"
            "BEGIN:VEVENT\r\n"
            "UID:sercop-test-alarm@ushay\r\n"
            "SUMMARY:Puja Actualizada por Ushay\r\n"
            "DTSTART:20261030T160000Z\r\n"
            "DTEND:20261030T163000Z\r\n"
            "BEGIN:VALARM\r\n"
            "ACTION:DISPLAY\r\n"
            "TRIGGER:-PT15M\r\n"
            "DESCRIPTION:Recordatorio\r\n"
            "END:VALARM\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )
        CalendarEvent.objects.create(
            user=self.user,
            title='Puja Actualizada por Ushay',
            start_date=self.utc.localize(datetime(2026, 10, 30, 16, 0)),
            end_date=self.utc.localize(datetime(2026, 10, 30, 16, 30)),
            uid='sercop-test-alarm@ushay',
            raw_ical=server_ical,
        )

        # Client sends stale If-Match and stale SUMMARY, plus X-MOZ-LASTACK
        client_ical = (
            "BEGIN:VCALENDAR\r\n"
            "VERSION:2.0\r\n"
            "BEGIN:VEVENT\r\n"
            "UID:sercop-test-alarm@ushay\r\n"
            "SUMMARY:Puja Vieja en Cache\r\n"
            "DTSTART:20261030T160000Z\r\n"
            "DTEND:20261030T163000Z\r\n"
            "X-MOZ-LASTACK:20261030T155500Z\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )
        body_bytes = client_ical.encode('utf-8')
        auth = base64.b64encode(b"licitaciones:password").decode('ascii')
        captured_status = {}

        def start_response(status, headers, exc_info=None):
            captured_status['status'] = status

        environ = {
            'REQUEST_METHOD': 'PUT',
            'PATH_INFO': '/licitaciones/default/sercop-test-alarm@ushay.ics',
            'SERVER_NAME': 'localhost',
            'SERVER_PORT': '8080',
            'wsgi.url_scheme': 'http',
            'CONTENT_TYPE': 'text/calendar; charset=utf-8',
            'CONTENT_LENGTH': str(len(body_bytes)),
            'HTTP_IF_MATCH': '"stale-etag-from-yesterday"',
            'HTTP_AUTHORIZATION': f'Basic {auth}',
            'wsgi.input': io.BytesIO(body_bytes),
            'wsgi.errors': io.StringIO(),
        }
        list(application(environ, start_response))
        self.assertTrue(
            captured_status['status'].startswith(('200', '201', '204')),
            f"Expected 2xx on alarm dismiss, got {captured_status['status']}",
        )
        ev = CalendarEvent.objects.get(uid='sercop-test-alarm@ushay')
        self.assertEqual(ev.title, 'Puja Actualizada por Ushay')
        self.assertIn('X-MOZ-LASTACK:20261030T155500Z', ev.raw_ical)

    def test_wsgi_recovers_from_closed_psycopg_connection(self):
        """Regression test: Gunicorn workers running Radicale WSGI do not fire
        Django's request_started/request_finished signals. If a driver socket
        is marked closed (.closed = 1), with_db_connection_lifecycle must reset
        it before handling the request instead of raising InterfaceError (HTTP 500)."""
        from unittest.mock import patch
        from caldav.wsgi import with_db_connection_lifecycle

        calls = []

        def dummy_app(environ, start_response):
            calls.append('app')
            start_response('200 OK', [])
            return [b'ok']

        fake_conn = Mock()
        fake_conn.connection = Mock(closed=1)
        wrapped = with_db_connection_lifecycle(dummy_app)

        with patch('django.db.connections.all', return_value=[fake_conn]), \
             patch('django.db.close_old_connections') as mock_close_old:
            res = wrapped({'REQUEST_METHOD': 'PROPFIND'}, lambda *a: None)

        self.assertEqual(res, [b'ok'])
        self.assertEqual(calls, ['app'])
        self.assertIsNone(fake_conn.connection)
        self.assertGreaterEqual(mock_close_old.call_count, 2)

    def test_parse_ical_truncates_overlong_summary_to_255(self):
        from caldav.storage import parse_ical_event
        long_summary = "S" * 320
        raw = (
            "BEGIN:VCALENDAR\r\n"
            "VERSION:2.0\r\n"
            "BEGIN:VEVENT\r\n"
            "UID:long-summary-test\r\n"
            f"SUMMARY:{long_summary}\r\n"
            "DTSTART:20261104T150000Z\r\n"
            "DTEND:20261104T153000Z\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )
        data = parse_ical_event(raw)
        self.assertEqual(len(data['title']), 255)




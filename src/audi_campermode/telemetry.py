"""Complete read-only telemetry, sanitized before leaving the vehicle adapter."""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
import re
import secrets
import threading
import time
import uuid

from .controller import BackendError
from .vehicle_fields import explain, ui_fields, public_field, VERSION

# Read-only jobs from Audi connector cb3f53e (see THIRD_PARTY_NOTICES.md). No arbitrary URLs.
JOBS = ('access', 'activeventilation', 'automation', 'auxiliaryheating', 'userCapabilities',
        'charging', 'chargingProfiles', 'batteryChargingCare', 'climatisation',
        'climatisationTimers', 'departureTimers', 'fuelStatus', 'vehicleLights', 'lvBattery',
        'readiness', 'vehicleHealthInspection', 'vehicleHealthWarnings', 'oilLevel',
        'measurements', 'batterySupport', 'chargingTimers', 'departureProfiles')
PRIVATE_KEY = re.compile(r'token|authorization|password|secret|cookie|credential|account|user(id|name)|email|(^|[_-])vin($|[_-])|vehicle.?id|diagnostic|stack|trace|error.?description|error.?message', re.I)
PRIVATE_VALUE = re.compile(r'https?://|bearer\s|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.', re.I)
VIN_VALUE = re.compile(r'\b(?=[A-HJ-NPR-Z0-9]{0,16}[0-9])[A-HJ-NPR-Z0-9]{17}\b')


def now():
    return datetime.now(timezone.utc).isoformat()


def sanitize(payload, private_value=''):
    redacted = []
    def walk(value, path='', depth=0):
        if depth > 40 or len(path.encode()) > 4096:
            redacted.append({'path': path, 'reason': 'depth_limit'})
            return None
        if isinstance(value, dict):
            out = {}
            for key, item in value.items():
                if (len(key.encode()) > 256 or PRIVATE_KEY.search(key)
                        or (path.endswith('/error') and key.lower() in {'message','description','detail'})
                        or PRIVATE_VALUE.search(key) or VIN_VALUE.search(key)
                        or (private_value and private_value.lower() in key.lower())):
                    # Do not echo an identifier embedded in a map key.
                    redacted.append({'path': path + '/[private-field]', 'reason': 'private_field'})
                    continue
                out[key] = walk(item, path + '/' + key.replace('~', '~0').replace('/', '~1'), depth+1)
            return out
        if isinstance(value, list):
            return [walk(v, path + '/' + str(i), depth+1) for i, v in enumerate(value)]
        if isinstance(value, str) and (len(value.encode()) > 4096 or PRIVATE_VALUE.search(value) or VIN_VALUE.search(value) or
                                     (private_value and private_value.lower() in value.lower())):
            redacted.append({'path': path, 'reason': 'private_or_oversize_value'})
            return None
        if isinstance(value, float) and not math.isfinite(value):
            redacted.append({'path': path, 'reason': 'nonfinite_value'})
            return None
        return value
    return walk(payload), redacted


def read_full(backend, cancelled=lambda: False):
    """Up to four bounded GETs; retain partial data and never wake the vehicle."""
    data, errors, received, redactions = {}, {}, {}, []
    deadline = time.monotonic() + 50
    endpoints = (
        ('selectivestatus', lambda: backend._call('GET', 'selectivestatus?jobs=' + ','.join(JOBS), 'read_full')),
        ('parkingposition', lambda: backend._call('GET', 'parkingposition', 'read_full')),
        ('trip_short', lambda: backend.read_trip('shortterm')),
        ('trip_long', lambda: backend.read_trip('longterm')),
    )
    for name, read in endpoints:
        if cancelled() or time.monotonic() >= deadline:
            errors[name] = 'cancelled' if cancelled() else 'read_deadline'
            continue
        try:
            payload = read()
            safe, removed = sanitize(payload, backend._vin)
            data[name] = safe
            redactions.extend({'endpoint': name, **item} for item in removed)
            received[name] = now()
        except BackendError as error:
            if error.authorization:
                raise
            errors[name] = error.code
    selective = data.get('selectivestatus', {})
    def has_error(value):
        if isinstance(value, dict):
            return any((key in {'error','errors'} and bool(item)) or has_error(item) for key,item in value.items())
        return isinstance(value, list) and any(has_error(item) for item in value)
    jobs_with_errors = [job for job,value in selective.items() if has_error(value)]
    return {'data': data, 'fetched_at': received, 'requested_jobs': list(JOBS),
            'returned_jobs': sorted(selective), 'missing_jobs': [j for j in JOBS if j not in selective],
            'endpoint_errors': errors, 'jobs_with_errors':jobs_with_errors, 'redacted': redactions,
            'complete': not errors and not jobs_with_errors and all(j in selective for j in JOBS),
            'note': 'Provider timestamps belong to each field. Missing is not unsupported; sub-item errors are preserved.'}


class SnapshotStore:
    """Bounded sanitized snapshots. Age marks staleness, never triggers a read.

    A separate SQLite file keeps telemetry writes out of the operation ledger.
    Only presentation data is restored; controllers never consume this cache.
    """
    def __init__(self, *, ttl=1800, capacity=16, clock=time.time, directory=None, binding='unconfigured', private_value=''):
        self.ttl, self.capacity, self.clock = ttl, capacity, clock
        self._items = {}
        self._lock = threading.RLock()
        self._key = secrets.token_bytes(32)
        self._binding, self._private_value = binding, private_value
        self._db = None
        self.storage_error = False
        self._observation = None
        self._restored = set()
        if directory is not None:
            try:
                from .operations import private_database
                self._db = private_database(directory, 'telemetry.sqlite3')
                with self._db:
                    self._db.execute('CREATE TABLE IF NOT EXISTS snapshots (id TEXT PRIMARY KEY, binding TEXT, created REAL, payload TEXT)')
                    self._db.execute('CREATE TABLE IF NOT EXISTS telemetry_state (binding TEXT PRIMARY KEY, cursor_key BLOB, observation TEXT)')
                    self._db.execute('DELETE FROM snapshots WHERE binding != ?', (binding,))
                    self._db.execute('DELETE FROM telemetry_state WHERE binding != ?', (binding,))
                    self._db.execute('INSERT OR IGNORE INTO telemetry_state VALUES (?,?,NULL)', (binding, self._key))
                row = self._db.execute('SELECT * FROM telemetry_state WHERE binding=?', (binding,)).fetchone()
                self._key = bytes(row['cursor_key'])
                if len(self._key) != 32:
                    raise ValueError('invalid_snapshot_storage')
                self._observation = json.loads(row['observation']) if row['observation'] else None
                if self._observation is not None and (not isinstance(self._observation, dict) or not isinstance(self._observation.get('value'), dict)):
                    raise ValueError('invalid_snapshot_storage')
                for row in self._db.execute('SELECT * FROM snapshots WHERE binding=? ORDER BY rowid DESC LIMIT ?', (binding, capacity)).fetchall()[::-1]:
                    payload = json.loads(row['payload'])
                    if not isinstance(payload, dict) or not isinstance(row['created'], (int,float)) or not math.isfinite(row['created']):
                        raise ValueError('invalid_snapshot_storage')
                    self._items[row['id']] = (row['created'], self._flatten(payload), payload, True)
                    self._restored.add(row['id'])
            except Exception:
                self.storage_error = True
                self._items.clear()
                self._observation = None
                if self._db is not None:
                    self._db.close()
                self._db = None

    @staticmethod
    def _flatten(payload):
        return explain(payload)

    def put(self, payload):
        # Defend the persistence boundary even for injected adapters.
        if not isinstance(payload, dict):
            raise ValueError('invalid_snapshot')
        payload, removed = sanitize(payload, self._private_value)
        if removed:
            payload.setdefault('redacted', []).extend(removed)
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        if len(encoded.encode()) > 3 * 1024 * 1024:
            raise ValueError('snapshot_too_large')
        snapshot_id, created = uuid.uuid4().hex, self.clock()
        entries = self._flatten(payload)
        with self._lock:
            persisted = False
            if self._db is not None:
                try:
                    with self._db:
                        self._db.execute('INSERT INTO snapshots VALUES (?,?,?,?)', (snapshot_id,self._binding,created,encoded))
                        self._db.execute('DELETE FROM snapshots WHERE id NOT IN (SELECT id FROM snapshots ORDER BY rowid DESC LIMIT ?)', (self.capacity,))
                    persisted = True
                except Exception:
                    self.storage_error = True
            while len(self._items) >= self.capacity:
                oldest = next(iter(self._items))
                del self._items[oldest]
                self._restored.discard(oldest)
            self._items[snapshot_id] = (created, entries, payload, persisted)
        return snapshot_id

    def latest_id(self):
        with self._lock:
            return next(reversed(self._items), None)

    def payload(self, snapshot_id):
        with self._lock:
            if snapshot_id not in self._items:
                raise ValueError('snapshot_expired')
            return copy.deepcopy(self._items[snapshot_id][2])

    def save_observation(self, observed):
        # Application-owned summary only, never camper phase, pending commands or settings.
        allowed = {'climate','climate_captured_at','battery_percent','battery_captured_at','remaining_climate_minutes'}
        observed, _ = sanitize({k:v for k,v in observed.items() if k in allowed}, self._private_value)
        if not observed:
            return
        with self._lock:
            if self._observation and self._observation['value'] == observed:
                return
            record = {'value':observed, 'saved_at':self.clock()}
            if self._db is not None:
                try:
                    with self._db:
                        self._db.execute('UPDATE telemetry_state SET observation=? WHERE binding=?', (json.dumps(record,allow_nan=False),self._binding))
                except Exception:
                    self.storage_error = True
            self._observation = record

    def observation(self):
        with self._lock:
            return copy.deepcopy(self._observation)

    def metadata(self, snapshot_id):
        if snapshot_id is None:
            return None
        with self._lock:
            if snapshot_id not in self._items:
                return {'snapshot_id':snapshot_id, 'expired':True}
            created, entries, payload, persisted = self._items[snapshot_id]
            elapsed = self.clock() - created
            return {'snapshot_id':snapshot_id, 'expired':False, 'stale':elapsed < 0 or elapsed >= self.ttl,
                    'saved_at':datetime.fromtimestamp(created,timezone.utc).isoformat(),
                    'age_seconds':round(max(0,elapsed)), 'freshness_remaining_seconds':round(max(0,self.ttl-elapsed)) if elapsed >= 0 else 0,
                    'restored':snapshot_id in self._restored, 'persisted':persisted,
                    'complete':payload.get('complete',False), 'total_entries':len(entries),
                    'fetched_at':payload.get('fetched_at',{}), 'missing_jobs':payload.get('missing_jobs',[]),
                    'jobs_with_errors':payload.get('jobs_with_errors',[]), 'endpoint_errors':payload.get('endpoint_errors',{}),
                    'redacted_count':len(payload.get('redacted',[]))}

    def _cursor(self, snapshot_id, offset, audience="mcp"):
        body = f'{VERSION}:{audience}:{snapshot_id}:{offset}'
        return f'{offset}.' + hmac.new(self._key, body.encode(), hashlib.sha256).hexdigest()

    def get(self, snapshot_id, cursor=None, *, audience="mcp"):
        with self._lock:
            if snapshot_id not in self._items:
                raise ValueError('snapshot_expired')
            if audience not in {'ui','mcp'}:
                raise ValueError('invalid_audience')
            entries = self._items[snapshot_id][1]
            if audience == 'ui':
                entries = ui_fields(entries)
            offset = 0
            if cursor is not None:
                if not isinstance(cursor, str) or not cursor.isascii() or len(cursor) > 128:
                    raise ValueError('invalid_cursor')
                try:
                    offset = int(cursor.split('.')[0])
                except (ValueError, AttributeError):
                    raise ValueError('invalid_cursor') from None
                if not 0 <= offset < len(entries) or not hmac.compare_digest(cursor, self._cursor(snapshot_id, offset, audience)):
                    raise ValueError('invalid_cursor')
            page, size = [], 0
            for entry in entries[offset:]:
                item = public_field(entry)
                n = len(json.dumps(item, ensure_ascii=False).encode())
                if page and (size + n > 24000 or len(page) >= 100):
                    break
                page.append(item)
                size += n
            end = offset + len(page)
            return {**self.metadata(snapshot_id), 'encoding':VERSION, 'audience':audience, 'total_entries':len(entries),
                    'entries':copy.deepcopy(page),
                    'next_cursor':self._cursor(snapshot_id,end,audience) if end < len(entries) else None}

    def close(self):
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def discard(self):
        """Invalidate even references captured by a concurrent snapshot request."""
        with self._lock:
            self.close()
            self._items.clear()
            self._observation = None
            self._restored.clear()
            self._key = secrets.token_bytes(32)
            self._binding = self._private_value = ''

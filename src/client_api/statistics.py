"""Client routes for listening statistics, history, insights and the year wrap."""
import re
from datetime import date, datetime, timezone

from flask import g, request

import listening_stats
from api import get_database, json_response
from client_api import client
from client_api.auth import client_error
from client_api.limits import library_limit

_DAY = re.compile(r'\d{4}-\d{2}-\d{2}')
_OFFSET = re.compile(r'-?\d{1,3}')
GROUPS = ('day', 'show', 'episode', 'hour')


def _offset() -> int | None:
    """The optional utcOffsetMinutes query value; ValueError names the fault."""
    raw = request.args.get('utcOffsetMinutes')
    if raw is None:
        return None
    if not _OFFSET.fullmatch(raw) or not -840 <= int(raw) <= 840:
        raise ValueError('utcOffsetMinutes must be a whole number from -840 to 840')
    return int(raw)


def _day(name: str) -> str:
    raw = request.args.get(name, '')
    try:
        if not _DAY.fullmatch(raw):
            raise ValueError
        date.fromisoformat(raw)
    except ValueError:
        raise ValueError(f'{name} must be a date as YYYY-MM-DD') from None
    return raw


@client.route('/listening/stats', methods=['GET'])
@library_limit
def listening_statistics():
    try:
        first, last = _day('from'), _day('to')
    except ValueError as exc:
        return client_error(str(exc), 400)
    group_by = request.args.get('groupBy')
    if group_by not in GROUPS:
        return client_error(f"groupBy must be one of {', '.join(GROUPS)}", 400)
    if first > last:
        return client_error('from must not be after to', 400)
    return json_response({'groups': listening_stats.stats_groups(get_database(), g.client_profile['id'], first, last, group_by)})


@client.route('/listening/stats/summary', methods=['GET'])
@library_limit
def listening_statistics_summary():
    try:
        offset = _offset()
    except ValueError as exc:
        return client_error(str(exc), 400)
    return json_response(listening_stats.summary(get_database(), g.client_profile['id'], offset, datetime.now(timezone.utc)))


@client.route('/listening/history', methods=['GET'])
@library_limit
def listening_history():
    limit = min(max(1, request.args.get('limit', 50, type=int)), 200)
    try:
        page = listening_stats.history(get_database(), g.client_profile['id'], request.args.get('cursor'), limit)
    except ValueError as exc:
        return client_error(str(exc), 400)
    return json_response(page)


@client.route('/listening/wrap/<year>', methods=['GET'])
@library_limit
def listening_year_wrap(year):
    if not (year.isascii() and year.isdigit()):  # an int converter would answer the router's non-JSON 404
        return client_error('No listening in that year', 404)
    year = int(year)
    try:
        offset = _offset()
    except ValueError as exc:
        return client_error(str(exc), 400)
    body = listening_stats.wrap(get_database(), g.client_profile['id'], year, offset, datetime.now(timezone.utc))
    if body is None:
        return client_error('No listening in that year', 404)
    return json_response(body)


@client.route('/listening/insights', methods=['GET'])
@library_limit
def listening_insights():
    return json_response(listening_stats.insights(get_database(), g.client_profile['id']))

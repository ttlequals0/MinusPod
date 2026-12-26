"""Web UI preferences: GET/PUT /settings/preferences."""
from flask import request

import ui_preferences
from api import api, error_response, get_database, json_response, log_request


@api.route('/settings/preferences', methods=['GET'])
@log_request
def get_ui_preferences():
    return json_response({'preferences': ui_preferences.effective(get_database())})


@api.route('/settings/preferences', methods=['PUT'])
@log_request
def put_ui_preferences():
    try:
        changes = ui_preferences.validate_changes(request.get_json(silent=True))
    except ValueError as exc:
        return error_response(str(exc), 400)
    return json_response({'preferences': ui_preferences.update(get_database(), changes)})

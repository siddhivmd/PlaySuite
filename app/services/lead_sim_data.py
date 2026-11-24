"""What the lead simulator supplies in place of a platform's own API.

A real lead form webhook carries only ids: the answers, the form's name and
a Messenger sender's name come from Meta's Graph API, and an agency's Excel
file is downloaded from the link in the WhatsApp message. The simulator
(services.lead_simulator) has no Meta or Periskope account to ask, so it puts
what those calls would return here first, then hands the webhook payload to
the real processor -- which asks services.meta_graph / services.agency as it
always does, and they answer from here.

Kept on ``flask.g``: the simulator runs the whole pipeline inside the one
request, so nothing needs to outlive it, no two requests can see each
other's data, and nothing is left behind. Read only while the simulator is
allowed (services.enquiries.simulator_allowed), so on a live server these
lookups always go to the real platform.
"""
from flask import g

from . import enquiries as enq


def _data():
    data = g.get("_lead_sim_data")
    if data is None:
        data = {"graph": {}, "media": {}, "agencies": {}}
        g._lead_sim_data = data
    return data


def put_graph(object_id, obj):
    _data()["graph"][str(object_id)] = obj


def graph(object_id):
    """The Graph object the simulator stored under this id, or None."""
    if not enq.simulator_allowed():
        return None
    return g.get("_lead_sim_data", {}).get("graph", {}).get(str(object_id))


def put_media(url, content):
    _data()["media"][url] = content


def media(url):
    """The file the simulator stored for this media link, or None."""
    if not enq.simulator_allowed():
        return None
    return g.get("_lead_sim_data", {}).get("media", {}).get(url)


def put_agencies(numbers):
    """Agency numbers (digits -> name) that count as agencies for this
    request only: the simulator's own when AGENCY_NUMBERS is empty."""
    _data()["agencies"].update(numbers)


def agencies():
    if not enq.simulator_allowed():
        return {}
    return dict(g.get("_lead_sim_data", {}).get("agencies", {}))

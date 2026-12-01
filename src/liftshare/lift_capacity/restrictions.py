from ..domain import InputError, integer, string_set, wording
from .contracts import Admission


def allowed(record, query, config):
    inventory = integer(record.dimensions.get('capacity', 0), 'current capacity')
    reserved = integer(record.dimensions.get('reserved', 0), 'allocated capacity')
    safety = integer(record.dimensions.get('buffer', 0), 'protected capacity')
    remaining = max(inventory-reserved-safety, 0)
    demand = integer(query.loading_requirements.get('requested', 1), 'demand', 1, 1000)
    need = string_set(query.loading_requirements.get('required', []), 'handling requirements')
    handling = string_set(record.dimensions.get('handles', []), 'handling coverage')
    if not need <= handling:
        return Admission.deny(record.key, 'unsupported-fulfillment')
    mode = wording(query.loading_requirements.get('channel', ''), 'fulfillment channel', 64)
    channels = string_set(record.dimensions.get('channels', []), 'available channels')
    if mode and channels and mode not in channels:
        return Admission.deny(record.key, 'channel-not-open')
    if remaining < demand:
        return Admission.deny(record.key, 'insufficient-unreserved-stock')
    release_at = integer(record.dimensions.get('order_until', record.until), 'fulfillment cutoff')
    transit = integer(record.dimensions.get('lead_seconds', 0), 'handling lead time')
    if query.at + transit >= release_at:
        return Admission.deny(record.key, 'dispatch-cutoff')
    return Admission.permit(record.key, available=remaining, ready_at=query.at+transit)


def explain_constraints(query, records):
    channels = set()
    aggregate = 0
    latest = None
    for item in records:
        try:
            active = string_set(item.dimensions.get('channels', []), 'available channels')
            capacity = integer(item.dimensions.get('available',0),'dispatchable capacity')
            ready = integer(item.dimensions.get('ready_at',query.at),'dispatch ready time')
        except InputError:
            continue
        channels.update(active)
        aggregate += capacity
        if latest is None or ready > latest:
            latest = ready
    need = integer(query.loading_requirements.get('requested',1),'requested volume',1,1000)
    return {'channels':sorted(channels),'dispatch_capacity':aggregate,'requested':need,
            'capacity_surplus':max(0,aggregate-need),'latest_ready':latest}




def extra_gate(brief, load):
    if load.get('short_side_cm',0) > brief.get('door_width_cm',120):
        return 'piece-cannot-pass-vehicle-door'
    if load.get('mass_kg',0) > brief.get('vehicle_mass',700):
        return 'single-piece-too-heavy-for-vehicle'
    return ''

from collections import Counter
from dataclasses import replace
from ..domain import integer, number, terms
from .contracts import Selection


def weighted_tags(item):
    genre = set(terms(item.record.group))
    return genre | {word for tag in item.record.tags for word in terms(tag)}


def choose(query, offers, source, tune, config):
    penalty = number(config.get('similarity_penalty', .18), 'redundancy penalty', 0, 1)
    urgent_before = integer(config.get('urgent_seconds', 900), 'urgency horizon', 1, 86400)
    remaining = {item.record.key:item for item in offers}
    selected = []
    groups = Counter()
    categories = Counter()
    words = {item.record.key:weighted_tags(item) for item in offers}
    while remaining and len(selected) < query.limit:
        next_batch = []
        for identity, candidate in remaining.items():
            group = candidate.record.group
            if groups[group] >= tune.diversity:
                continue
            relevant, fresh = tune.values(candidate, query)
            overlap = max((len(words[identity] & words[used.record.key]) /
                           max(1, len(words[identity] | words[used.record.key])) for used in selected), default=0)
            wait = max(0, candidate.record.until-query.at)
            expiring = max(0, 1 - wait / urgent_before)
            utility = relevant/(1+relevant) + .2*fresh + .12*expiring - penalty*overlap
            collection_basis = candidate.collection_basis | {'freshness':round(fresh, 5), 'redundancy':round(overlap, 5),
                                        'expires_in':wait, 'group':group}
            next_batch.append(replace(candidate, score=utility, collection_basis=collection_basis))
        if not next_batch:
            break
        winner = min(next_batch, key=lambda item:(-item.score,item.record.key))
        groups[winner.record.group] += 1
        categories.update(words[winner.record.key])
        selected.append(winner)
        remaining.pop(winner.record.key)
    return Selection(tuple(selected), {'group_counts':dict(groups),'distinct_terms':len(categories),
                                       'unused_candidates':len(remaining)})


def decision_metrics(query, selected, tuning):
    seen = Counter(item.record.group for item in selected.selected_loads)
    size = sum(seen.values())
    repeated = sum(n*(n-1) for n in seen.values())
    diversity = 1-repeated/(size*(size-1)) if size > 1 else 0
    urgency = [item.collection_basis.get('expires_in', 0) for item in selected.selected_loads]
    return {'groups':len(seen),'different_group_fraction':round(diversity,6),
            'soonest_expiry_seconds':min(urgency,default=None),'cap':tuning.diversity}




def final_policy(query, chosen):
    from dataclasses import replace

    capacity_l = query.loading_requirements.get('vehicle_volume',3000)
    lift_door = query.loading_requirements.get('door_width_cm',120)
    weight = query.loading_requirements.get('vehicle_mass',700)
    windows = []
    dispatchable = []
    for cargo in chosen.selected_loads:
        measurements = cargo.record.dimensions
        minimum_door = min(lift_door,measurements.get('lift_width_cm',0))
        envelope = {'by_volume':capacity_l-measurements.get('volume_l',0),
                    'by_weight':weight-measurements.get('mass_kg',0),
                    'by_opening':minimum_door-measurements.get('short_side_cm',0)}
        interval = (cargo.collection_basis.get('start'),cargo.collection_basis.get('end'))
        windows.append(interval)
        freight_ok = all(lane>=0 for lane in envelope.values())
        dispatchable.append(replace(cargo,collection_basis=cargo.collection_basis | {'capacity_headroom':envelope,'standalone_fit':freight_ok}))
    starts = [begin for begin,end in windows if begin is not None]
    ends = [end for begin,end in windows if end is not None]
    overlap = max(0,min(ends)-max(starts)) if starts and ends else 0
    return replace(chosen,selected_loads=tuple(dispatchable),loading_summary=chosen.loading_summary | {'shared_collection_seconds':overlap,
                    'available_collection_windows':windows})

from dataclasses import dataclass
from ..domain import InputError, integer, string_set
from .contracts import Instruction, identifier, integral


@dataclass(frozen=True)
class LoadingUnit:
    address: str
    cubic: int
    weight: int
    lift_cm: int
    maximum_side: int

    @classmethod
    def from_record(cls, piece):
        handoff = identifier(piece, 'collection_code')
        volume = integral(piece,'volume_l',0)
        mass = integral(piece,'mass_kg',0)
        width = integral(piece,'lift_width_cm',0,largest=400)
        side = integral(piece,'short_side_cm',0,largest=400)
        if not all((handoff,volume,mass,width,side)):
            raise InputError('pickup requires measured dimensions')
        return cls(handoff,volume,mass,width,side)


def issue(query, selection):
    liters = integer(query.loading_requirements.get('vehicle_volume',3000),'vehicle volume',1,100000)
    weight_limit = integer(query.loading_requirements.get('vehicle_mass',700),'vehicle mass capacity',1,10000)
    door = integer(query.loading_requirements.get('door_width_cm',120),'vehicle opening',1,400)
    maximum_stops = integer(query.loading_requirements.get('max_stops',40),'maximum collection stops',1,40)
    addresses = set()
    loaded = []
    for entry in selection.selected_loads:
        try:
            piece = LoadingUnit.from_record(entry.record)
        except InputError:
            continue
        if piece.cubic > liters or piece.weight > weight_limit or piece.maximum_side > min(piece.lift_cm,door):
            continue
        if piece.address not in addresses and len(addresses)>=maximum_stops:
            continue
        addresses.add(piece.address)
        loaded.append((piece,entry))
        liters -= piece.cubic
        weight_limit -= piece.weight
    loaded.sort(key=lambda item:(-item[0].weight,-item[0].cubic,item[1].record.key))
    work = tuple({'id':entry.record.key,'collect':piece.address,'load_order':slot,
                  'weight_kg':piece.weight,'capacity_l':piece.cubic,'overlap':entry.collection_basis.get('overlap_seconds',0)}
                 for slot,(piece,entry) in enumerate(loaded,1))
    if not work:
        return Instruction.manual('book-separate-furniture-collection', free_liters=liters)
    return Instruction('stage-shared-vehicle', work, ('load-heavy-items-near-bulkhead',),
                       details={'free_liters':liters,'free_kilograms':weight_limit})


def checks_for(instruction):
    volume_used = 0
    total_mass = 0
    visited = set()
    for item in instruction.items:
        volume_used += item['capacity_l']
        total_mass += item['weight_kg']
        visited.add(item['collect'])
    return {'capacity_reserved_l':volume_used,'weight_reserved_kg':total_mass,'stops':len(visited),
            'load_overlaps':min((item['overlap'] for item in instruction.items),default=None)}




def ops_check(brief, items):
    by_address = {}
    volume = mass = 0
    for piece in items:
        volume += piece['capacity_l']
        mass += piece['weight_kg']
        details = by_address.setdefault(piece['collect'],{'order':[],'max_windows_overlap':0})
        details['order'].append(piece['load_order'])
        details['max_windows_overlap'] = max(details['max_windows_overlap'],piece['overlap'])
    return {'loading_by_stop':by_address,'mass_remaining_kg':brief.get('vehicle_mass',700)-mass,
            'vehicle_free_l':brief.get('vehicle_volume',3000)-volume}

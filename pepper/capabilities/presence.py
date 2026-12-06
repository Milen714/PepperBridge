import logging

log = logging.getLogger(__name__)


class PresenceCapability(object):
    """Presence lookup backed by Pepper perception or the LD2410 radar."""

    def __init__(self, source="esp32", memory=None, radar_client=None):
        source = self.validate_source(source)
        if source == "pepper" and memory is None:
            raise ValueError("Pepper presence requires ALMemory")
        if source in ("esp32", "ld2410") and radar_client is None:
            raise ValueError("Radar presence requires a radar client")
        self.source = source
        self.memory = memory
        self.radar_client = radar_client

    @staticmethod
    def validate_source(source):
        source = (source or "").strip().lower()
        if source not in ("pepper", "esp32", "ld2410"):
            raise ValueError("PRESENCE_SOURCE must be 'pepper', 'esp32' or 'ld2410'")
        return source

    def is_person_present(self, max_distance=2.0):
        if self.source in ("esp32", "ld2410"):
            return self.radar_client.person_present()
        people = self.memory.getData("PeoplePerception/VisiblePeopleList") or []
        for person_id in people:
            try:
                distance = self.memory.getData(
                    "PeoplePerception/Person/{}/Distance".format(person_id)
                )
                if distance <= max_distance:
                    return True
            except Exception as exc:
                log.exception("Could not read Pepper person distance")
                raise RuntimeError(
                    "Pepper perception could not read person %s distance: %s" %
                    (person_id, exc)
                )
        return False

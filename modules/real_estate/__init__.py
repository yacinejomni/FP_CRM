"""Real estate module (placeholder until we get the client's requirements).

This is where everything specific to the real estate client goes. The core is never
edited for it. Planned content (to confirm with the client):

    models.py   Property (type, sale/rent, price, surface, rooms, location, status, photos,
                owner -> contacts.Contact), Visit (property, contact, agent, date, feedback),
                ContactProfile (buyer/seller/tenant/landlord flags, budget, search criteria)
    service.py  matching properties <-> client criteria
    router.py   /real-estate/properties, /real-estate/visits ...

Table names are prefixed with `re_` so modules never collide.
"""

from crm_core.modules import CRMModule

# from modules.real_estate.router import router

module = CRMModule(
    name="real_estate",
    label="Real estate",
    depends=["contacts"],
    routers=[],  # [router]
    permissions={
        # "properties.read": "View properties",
        # "properties.manage": "Create and edit properties",
    },
    default_roles={
        # "manager": ["properties.*"],
        # "agent": ["properties.read"],
    },
)

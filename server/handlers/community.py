"""
Community world handlers (worlds are stored locally: services/community_worlds.py):
  - g2_cwGetCanEnter
  - g2_cwTrackVisit
  - g2_cwTryPurchaseFuel
  - g2_cwEditPermissions
"""

from services import community_worlds


async def handle_cw_get_can_enter(body: dict) -> dict:
    return await community_worlds.can_enter(body)


async def handle_cw_track_visit(body: dict) -> dict:
    await community_worlds.track_visit(body)
    return {"success": 1}


async def handle_cw_try_purchase_fuel(body: dict) -> dict:
    # Worlds never run out of fuel on this server.
    return {
        "success": 1,
        "newCurrency": 0,
        "fuelExpireTimestamp": community_worlds.FOREVER,
        "cost": 0,
    }


async def handle_cw_edit_permissions(body: dict) -> dict:
    ok = await community_worlds.edit_permissions(body)
    if not ok:
        print(f"[cw] permission change refused for {body.get('accountID')} on {community_worlds.name_from_body(body)}")
    return {"success": 1}

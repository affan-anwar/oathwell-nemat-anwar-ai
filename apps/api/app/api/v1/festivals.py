from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import current_user, require_perm
from app.db.session import get_db
from app.services import festivals

router = APIRouter(prefix="/workspaces/{ws}/festivals", tags=["festivals"])


@router.get("")
def festivals_for_year(ws: str, year: int = Query(ge=festivals.FIRST_YEAR, le=festivals.LAST_YEAR), db=Depends(get_db), user=Depends(current_user)):
    """Every festival and occasion of one year. Each event says whether its date is confirmed or an estimate, and where it came from."""
    require_perm(db, user, ws, "read")
    try:
        events = festivals.events_for_year(year)
    except ValueError as e:
        raise HTTPException(422, str(e))
    return {"year": year, "events": events, "categories": festivals.CATEGORIES, "coverage": festivals.coverage(), "not_included": festivals.NOT_INCLUDED}

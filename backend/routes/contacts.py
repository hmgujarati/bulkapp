"""Contact management routes"""
from fastapi import APIRouter, HTTPException, Depends, Query, UploadFile, File
from datetime import datetime, timezone
from typing import Optional, List
import logging
import re

from models.contact_schemas import (
    Contact, ContactCreate, ContactUpdate, ContactBulkImport,
    ContactGroup, ContactGroupCreate, ContactGroupUpdate, GroupRecipientsRequest,
    AutoMessageSettings, AutoMessageSettingsUpdate
)
from utils.auth import get_current_user
from utils.database import db
from utils.helpers import normalize_phone_number
import phonenumbers

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/contacts", tags=["Contacts"])


def normalize_phone(phone: str, default_country_code: str = "+91", row_country_code: str = None) -> str:
    """E.164 that keeps a number's own country code; local numbers get the row's
    country code column if present, else the default country."""
    cc = re.sub(r'\D', '', row_country_code or '')
    raw = str(phone or '').strip()
    if cc and not raw.startswith('+') and not re.sub(r'\D', '', raw).startswith('00'):
        digits = re.sub(r'\D', '', raw).lstrip('0')
        candidate = normalize_phone_number('+' + digits) if digits.startswith(cc) else None
        if candidate and candidate.startswith('+' + cc) and len(digits) > len(cc) + 6:
            return candidate
        return normalize_phone_number('+' + cc + digits)
    return normalize_phone_number(raw, default_country_code)


async def _reject_duplicate_phone(user_id: str, phone: str, exclude_id: str = None):
    query = {"userId": user_id, "phone": phone}
    if exclude_id:
        query["id"] = {"$ne": exclude_id}
    existing = await db.contacts.find_one(query, {"_id": 0, "name": 1})
    if existing:
        raise HTTPException(
            status_code=409,
            detail=f"{phone} is already saved as '{existing.get('name') or 'no name'}' — edit that contact instead"
        )


def is_deliverable(e164: str) -> bool:
    try:
        return phonenumbers.is_valid_number(phonenumbers.parse(e164, None))
    except phonenumbers.NumberParseException:
        return False


async def _owned_group_ids(user_id: str, group_ids) -> List[str]:
    if not group_ids:
        return []
    groups = await db.contact_groups.find(
        {"userId": user_id, "id": {"$in": list(group_ids)}}, {"_id": 0, "id": 1}
    ).to_list(None)
    return [g["id"] for g in groups]


async def migrate_contact_groups():
    """One-time: single groupId -> groupIds list."""
    res = await db.contacts.update_many(
        {"groupIds": {"$exists": False}},
        [{"$set": {"groupIds": {"$cond": [{"$gt": ["$groupId", ""]}, ["$groupId"], []]}}},
         {"$unset": ["groupId", "groupName"]}]
    )
    if res.modified_count:
        logger.info(f"Migrated {res.modified_count} contacts to multi-group groupIds")
    await db.contacts.create_index([("userId", 1), ("phone", 1)])
    await db.contacts.create_index([("userId", 1), ("groupIds", 1)])


# ==================== Contact Groups ====================

@router.get("/groups")
async def get_contact_groups(current_user=Depends(get_current_user)):
    """Get all contact groups for the user"""
    groups = await db.contact_groups.find(
        {"userId": current_user.userId},
        {"_id": 0}
    ).sort("name", 1).to_list(100)
    
    # Get contact counts using aggregation (single query instead of N+1)
    count_pipeline = [
        {"$match": {"userId": current_user.userId, "groupIds.0": {"$exists": True}}},
        {"$unwind": "$groupIds"},
        {"$group": {"_id": "$groupIds", "count": {"$sum": 1}}}
    ]
    counts = await db.contacts.aggregate(count_pipeline).to_list(100)
    count_map = {c["_id"]: c["count"] for c in counts}
    
    # Map counts to groups
    for group in groups:
        group["contactCount"] = count_map.get(group["id"], 0)
    
    return {"groups": groups}


@router.post("/groups")
async def create_contact_group(
    group_data: ContactGroupCreate,
    current_user=Depends(get_current_user)
):
    """Create a new contact group"""
    group = ContactGroup(
        userId=current_user.userId,
        name=group_data.name,
        description=group_data.description,
        color=group_data.color
    )
    
    group_dict = group.model_dump()
    group_dict['createdAt'] = group_dict['createdAt'].isoformat()
    group_dict['updatedAt'] = group_dict['updatedAt'].isoformat()
    
    await db.contact_groups.insert_one(group_dict)
    
    # Remove MongoDB _id before returning
    group_dict.pop('_id', None)
    
    return {"message": "Group created", "group": group_dict}


@router.put("/groups/{group_id}")
async def update_contact_group(
    group_id: str,
    group_data: ContactGroupUpdate,
    current_user=Depends(get_current_user)
):
    """Update a contact group"""
    existing = await db.contact_groups.find_one({
        "id": group_id,
        "userId": current_user.userId
    })
    
    if not existing:
        raise HTTPException(status_code=404, detail="Group not found")
    
    update_data = {k: v for k, v in group_data.model_dump().items() if v is not None}
    update_data['updatedAt'] = datetime.now(timezone.utc).isoformat()
    
    await db.contact_groups.update_one(
        {"id": group_id},
        {"$set": update_data}
    )
    
    return {"message": "Group updated"}


@router.delete("/groups/{group_id}")
async def delete_contact_group(
    group_id: str,
    current_user=Depends(get_current_user)
):
    """Delete a group. Contacts only in this group are deleted; contacts that are
    also in other groups stay and just leave this group."""
    result = await db.contact_groups.delete_one({
        "id": group_id,
        "userId": current_user.userId
    })
    
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Group not found")
    
    deleted = await db.contacts.delete_many(_only_in_group(current_user.userId, group_id))
    kept = await db.contacts.update_many(
        {"userId": current_user.userId, "groupIds": group_id},
        {"$pull": {"groupIds": group_id}}
    )
    
    return {
        "message": "Group deleted",
        "contactsDeleted": deleted.deleted_count,
        "contactsKept": kept.modified_count,
    }


def _only_in_group(user_id: str, group_id: str) -> dict:
    return {"userId": user_id, "groupIds": {"$size": 1, "$all": [group_id]}}


async def _ungrouped(user_id: str) -> dict:
    """No group at all, or only ids of groups that no longer exist."""
    existing = await db.contact_groups.distinct("id", {"userId": user_id})
    return {"userId": user_id, "groupIds": {"$nin": existing}}


@router.get("/groups/{group_id}/delete-preview")
async def preview_group_delete(group_id: str, current_user=Depends(get_current_user)):
    """How many contacts would be deleted vs kept if this group is deleted."""
    if not await db.contact_groups.find_one({"id": group_id, "userId": current_user.userId}, {"_id": 1}):
        raise HTTPException(status_code=404, detail="Group not found")
    only_here = await db.contacts.count_documents(_only_in_group(current_user.userId, group_id))
    total = await db.contacts.count_documents({"userId": current_user.userId, "groupIds": group_id})
    return {"contactsDeleted": only_here, "contactsKept": total - only_here}


@router.get("/ungrouped/count")
async def count_ungrouped_contacts(current_user=Depends(get_current_user)):
    return {"count": await db.contacts.count_documents(await _ungrouped(current_user.userId))}


@router.delete("/ungrouped")
async def delete_ungrouped_contacts(current_user=Depends(get_current_user)):
    """Delete every contact that is not in any group."""
    result = await db.contacts.delete_many(await _ungrouped(current_user.userId))
    n = result.deleted_count
    return {"message": f"Deleted {n} contact{'' if n == 1 else 's'} without a group", "deleted": n}


@router.post("/groups/recipients")
async def get_group_recipients(
    request: GroupRecipientsRequest,
    current_user=Depends(get_current_user)
):
    """All numbers in the selected groups, each number once (groups are not modified)."""
    group_ids = await _owned_group_ids(current_user.userId, request.groupIds)
    if not group_ids:
        raise HTTPException(status_code=400, detail="Select at least one group")
    cursor = db.contacts.find(
        {"userId": current_user.userId, "groupIds": {"$in": group_ids}},
        {"_id": 0, "phone": 1, "name": 1, "groupIds": 1}
    ).sort("createdAt", 1)
    selected = set(group_ids)
    seen, recipients, total = set(), [], 0
    async for c in cursor:
        # A number in 2 selected groups counts twice here, then is sent once
        total += len(selected.intersection(c.get('groupIds') or [])) or 1
        key = re.sub(r'\D', '', c.get('phone') or '')
        if not key or key in seen:
            continue
        seen.add(key)
        recipients.append({"phone": c['phone'], "name": c.get('name') or ''})
    return {
        "recipients": recipients,
        "total": total,
        "duplicatesRemoved": total - len(recipients),
        "groupCount": len(group_ids),
    }


# ==================== Contacts ====================

@router.get("")
async def get_contacts(
    current_user=Depends(get_current_user),
    group_id: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    has_birthday: Optional[bool] = Query(None),
    has_anniversary: Optional[bool] = Query(None),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200)
):
    """Get contacts with optional filters"""
    query = {"userId": current_user.userId}
    
    if group_id:
        query["groupIds"] = group_id
    
    if search:
        pattern = re.escape(search.strip())
        query["$or"] = [
            {"name": {"$regex": pattern, "$options": "i"}},
            {"email": {"$regex": pattern, "$options": "i"}},
            {"company": {"$regex": pattern, "$options": "i"}},
            {"phone": {"$regex": pattern, "$options": "i"}}
        ]
    
    if has_birthday is True:
        query["dob"] = {"$ne": None, "$exists": True}
    
    if has_anniversary is True:
        query["anniversary"] = {"$ne": None, "$exists": True}
    
    total = await db.contacts.count_documents(query)
    
    contacts = await db.contacts.find(
        query,
        {"_id": 0}
    ).sort("name", 1).skip(skip).limit(limit).to_list(limit)
    
    return {
        "contacts": contacts,
        "total": total,
        "skip": skip,
        "limit": limit
    }


@router.get("/{contact_id}")
async def get_contact(
    contact_id: str,
    current_user=Depends(get_current_user)
):
    """Get a single contact"""
    contact = await db.contacts.find_one(
        {"id": contact_id, "userId": current_user.userId},
        {"_id": 0}
    )
    
    if not contact:
        raise HTTPException(status_code=404, detail="Contact not found")
    
    return {"contact": contact}


@router.post("")
async def create_contact(
    contact_data: ContactCreate,
    current_user=Depends(get_current_user)
):
    """Create a new contact"""
    # Get user's auto-message settings for default country code
    settings = await db.auto_message_settings.find_one({"userId": current_user.userId})
    default_code = settings.get('defaultCountryCode', '+91') if settings else '+91'
    
    # Normalize phone number
    normalized_phone = normalize_phone(contact_data.phone, default_code, contact_data.countryCode)
    if not normalized_phone or not is_deliverable(normalized_phone):
        raise HTTPException(status_code=400, detail="Invalid phone number — check the number and its country code")
    await _reject_duplicate_phone(current_user.userId, normalized_phone)
    group_ids = await _owned_group_ids(current_user.userId, contact_data.groupIds)
    
    contact = Contact(
        userId=current_user.userId,
        name=contact_data.name,
        email=contact_data.email,
        company=(contact_data.company or '').strip() or None,
        phone=normalized_phone,
        countryCode=default_code,
        dob=contact_data.dob,
        anniversary=contact_data.anniversary,
        groupIds=group_ids,
        notes=contact_data.notes,
        sendBirthdayWish=contact_data.sendBirthdayWish,
        sendAnniversaryWish=contact_data.sendAnniversaryWish
    )
    
    contact_dict = contact.model_dump()
    contact_dict['createdAt'] = contact_dict['createdAt'].isoformat()
    contact_dict['updatedAt'] = contact_dict['updatedAt'].isoformat()
    
    await db.contacts.insert_one(contact_dict)
    
    # Remove MongoDB _id before returning
    contact_dict.pop('_id', None)
    
    return {"message": "Contact created", "contact": contact_dict}


@router.put("/{contact_id}")
async def update_contact(
    contact_id: str,
    contact_data: ContactUpdate,
    current_user=Depends(get_current_user)
):
    """Update a contact"""
    existing = await db.contacts.find_one({
        "id": contact_id,
        "userId": current_user.userId
    })
    
    if not existing:
        raise HTTPException(status_code=404, detail="Contact not found")
    
    update_data = {k: v for k, v in contact_data.model_dump().items() if v is not None}
    
    # Normalize phone if provided
    if 'phone' in update_data:
        settings = await db.auto_message_settings.find_one({"userId": current_user.userId})
        default_code = settings.get('defaultCountryCode', '+91') if settings else '+91'
        update_data['phone'] = normalize_phone(update_data['phone'], default_code)
        if not update_data['phone'] or not is_deliverable(update_data['phone']):
            raise HTTPException(status_code=400, detail="Invalid phone number — check the number and its country code")
        await _reject_duplicate_phone(current_user.userId, update_data['phone'], exclude_id=contact_id)
    
    if 'groupIds' in update_data:
        update_data['groupIds'] = await _owned_group_ids(current_user.userId, update_data['groupIds'])
    
    update_data['updatedAt'] = datetime.now(timezone.utc).isoformat()
    
    await db.contacts.update_one(
        {"id": contact_id},
        {"$set": update_data}
    )
    
    return {"message": "Contact updated"}


@router.delete("/{contact_id}")
async def delete_contact(
    contact_id: str,
    current_user=Depends(get_current_user)
):
    """Delete a contact"""
    result = await db.contacts.delete_one({
        "id": contact_id,
        "userId": current_user.userId
    })
    
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Contact not found")
    
    return {"message": "Contact deleted"}


@router.post("/bulk-import")
async def bulk_import_contacts(
    import_data: ContactBulkImport,
    current_user=Depends(get_current_user)
):
    """Bulk import (send in chunks of ~1000). A number already saved is not duplicated —
    it's just added to the selected group(s)."""
    from pymongo import InsertOne, UpdateOne
    group_ids = await _owned_group_ids(current_user.userId, import_data.groupIds)
    errors, rows = [], {}
    for idx, c in enumerate(import_data.contacts):
        phone = normalize_phone(c.phone, import_data.defaultCountryCode, c.countryCode)
        if not phone or not is_deliverable(phone):
            errors.append(f"Row {idx + 1}: invalid phone '{c.phone}'")
            continue
        if phone in rows:  # repeated number inside the file -> later non-blank values win
            filled = {k: v for k, v in c.model_dump().items() if v not in (None, '', [])}
            c = rows[phone].model_copy(update=filled)
        rows[phone] = c
    
    existing = {
        e['phone']: e for e in await db.contacts.find(
            {"userId": current_user.userId, "phone": {"$in": list(rows)}},
            {"_id": 0, "id": 1, "phone": 1, "name": 1, "company": 1, "groupIds": 1}
        ).to_list(None)
    }
    now_iso = datetime.now(timezone.utc).isoformat()
    ops, imported, added_to_group, updated, unchanged = [], 0, 0, 0, 0
    for phone, c in rows.items():
        ex = existing.get(phone)
        if ex:
            new_groups = [g for g in group_ids if g not in (ex.get('groupIds') or [])]
            update = {"$set": {"updatedAt": now_iso}}
            if new_groups:
                update["$addToSet"] = {"groupIds": {"$each": new_groups}}
            # A name / company in the new file replaces the saved one (blank cells keep it)
            for field in ('name', 'company'):
                value = (getattr(c, field) or '').strip()
                if value and value != (ex.get(field) or ''):
                    update["$set"][field] = value
            details_changed = len(update["$set"]) > 1
            if new_groups or details_changed:
                ops.append(UpdateOne({"id": ex['id']}, update))
            if new_groups:
                added_to_group += 1
            if details_changed:
                updated += 1
            if not new_groups and not details_changed:
                unchanged += 1
            continue
        contact = Contact(
            userId=current_user.userId, name=(c.name or '').strip(), email=c.email or None, phone=phone,
            company=(c.company or '').strip() or None,
            countryCode=c.countryCode or import_data.defaultCountryCode,
            dob=c.dob or None, anniversary=c.anniversary or None, groupIds=group_ids, notes=c.notes,
            sendBirthdayWish=c.sendBirthdayWish, sendAnniversaryWish=c.sendAnniversaryWish
        ).model_dump()
        contact['createdAt'] = contact['createdAt'].isoformat()
        contact['updatedAt'] = contact['updatedAt'].isoformat()
        ops.append(InsertOne(contact))
        imported += 1
    if ops:
        await db.contacts.bulk_write(ops, ordered=False)
    
    duplicates_in_file = len(import_data.contacts) - len(errors) - len(rows)
    return {
        "message": f"Import complete: {imported} new, {added_to_group} existing added to group, {updated} updated, {unchanged} already there",
        "imported": imported,
        "addedToGroup": added_to_group,
        "updated": updated,
        "skipped": unchanged,
        "duplicatesInFile": duplicates_in_file,
        "invalid": len(errors),
        "errors": errors[:10]
    }


# ==================== Auto-Message Settings ====================

@router.get("/settings/auto-messages")
async def get_auto_message_settings(current_user=Depends(get_current_user)):
    """Get auto-message settings"""
    settings = await db.auto_message_settings.find_one(
        {"userId": current_user.userId},
        {"_id": 0}
    )
    
    if not settings:
        # Return defaults
        settings = {
            "defaultCountryCode": "+91",
            "birthdayEnabled": True,
            "birthdayTime": "09:00",
            "birthdayTemplateName": "",
            "birthdayMessagePreview": "Happy Birthday {{name}}! Wishing you a wonderful day filled with joy and happiness!",
            "birthdayTemplateVariableCount": 1,
            "anniversaryEnabled": True,
            "anniversaryTime": "09:00",
            "anniversaryTemplateName": "",
            "anniversaryMessagePreview": "Happy Anniversary {{name}}! Wishing you many more years of love and happiness!",
            "anniversaryTemplateVariableCount": 1,
            "timezone": "Asia/Kolkata"
        }
    
    return {"settings": settings}


@router.put("/settings/auto-messages")
async def update_auto_message_settings(
    settings_data: AutoMessageSettingsUpdate,
    current_user=Depends(get_current_user)
):
    """Update auto-message settings"""
    update_data = {k: v for k, v in settings_data.model_dump().items() if v is not None}
    update_data['updatedAt'] = datetime.now(timezone.utc).isoformat()
    update_data['userId'] = current_user.userId
    
    await db.auto_message_settings.update_one(
        {"userId": current_user.userId},
        {"$set": update_data},
        upsert=True
    )
    
    return {"message": "Settings updated"}


# ==================== Birthday/Anniversary Stats ====================

@router.get("/stats/upcoming")
async def get_upcoming_events(
    current_user=Depends(get_current_user),
    days: int = Query(30, ge=1, le=365)
):
    """Get upcoming birthdays and anniversaries"""
    from datetime import date, timedelta
    
    today = date.today()
    
    # Get contacts with DOB or anniversary - only fetch required fields
    contacts = await db.contacts.find(
        {
            "userId": current_user.userId,
            "$or": [
                {"dob": {"$ne": None}},
                {"anniversary": {"$ne": None}}
            ]
        },
        {"_id": 0, "id": 1, "name": 1, "phone": 1, "dob": 1, "anniversary": 1}
    ).to_list(500)  # Reasonable limit for upcoming events check
    
    upcoming_birthdays = []
    upcoming_anniversaries = []
    
    for contact in contacts:
        # Check birthday
        if contact.get('dob'):
            try:
                dob = datetime.strptime(contact['dob'], "%Y-%m-%d").date()
                this_year_bday = dob.replace(year=today.year)
                if this_year_bday < today:
                    this_year_bday = dob.replace(year=today.year + 1)
                
                days_until = (this_year_bday - today).days
                if 0 <= days_until <= days:
                    upcoming_birthdays.append({
                        "contact": contact,
                        "date": this_year_bday.isoformat(),
                        "daysUntil": days_until,
                        "age": this_year_bday.year - dob.year
                    })
            except Exception:
                pass
        
        # Check anniversary
        if contact.get('anniversary'):
            try:
                anni = datetime.strptime(contact['anniversary'], "%Y-%m-%d").date()
                this_year_anni = anni.replace(year=today.year)
                if this_year_anni < today:
                    this_year_anni = anni.replace(year=today.year + 1)
                
                days_until = (this_year_anni - today).days
                if 0 <= days_until <= days:
                    upcoming_anniversaries.append({
                        "contact": contact,
                        "date": this_year_anni.isoformat(),
                        "daysUntil": days_until,
                        "years": this_year_anni.year - anni.year
                    })
            except Exception:
                pass
    
    # Sort by days until
    upcoming_birthdays.sort(key=lambda x: x['daysUntil'])
    upcoming_anniversaries.sort(key=lambda x: x['daysUntil'])
    
    return {
        "birthdays": upcoming_birthdays[:20],
        "anniversaries": upcoming_anniversaries[:20],
        "totalBirthdays": len(upcoming_birthdays),
        "totalAnniversaries": len(upcoming_anniversaries)
    }

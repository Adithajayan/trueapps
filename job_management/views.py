from django.shortcuts import render, redirect, get_object_or_404
from django.http import JsonResponse
from django.db.models import Case, When, IntegerField
from django.views.decorators.http import require_POST
from datetime import timedelta, date as dt_date
import json
import re
import calendar
from customer.models import Customer
from .models import Job


DUE_SOON_DAYS = 15
TOTAL_PLAN_SERVICES = 10
_SCHEDULE_TAG_RE = re.compile(r"\n?\[\[TRUEAPPS_S5:(\{.*?\})\]\]\s*$", re.DOTALL)


def _add_months(d, months):
    total_months = d.year * 12 + (d.month - 1) + months
    year = total_months // 12
    month = (total_months % 12) + 1
    last_day = calendar.monthrange(year, month)[1]
    return dt_date(year, month, min(d.day, last_day))


def _interval_label(service_num):
    months = service_num * 6
    if months < 12:
        return f"{months} Months"
    years = months / 12
    if years.is_integer():
        y = int(years)
        return "1 Year" if y == 1 else f"{y} Years"
    return f"{years:.1f} Years"


def _extract_service_data(raw_text):
    text = raw_text or ""
    match = _SCHEDULE_TAG_RE.search(text)
    if not match:
        return text.strip(), {"done": {}}
    clean_text = text[:match.start()].strip()
    try:
        parsed = json.loads(match.group(1))
        done_raw = parsed.get("done") if isinstance(parsed, dict) else {}
        if not isinstance(done_raw, dict):
            done_raw = {}
        clean_done = {str(k): str(v) for k, v in done_raw.items() if str(k).isdigit()}
        return clean_text, {"done": clean_done}
    except (ValueError, TypeError):
        return clean_text, {"done": {}}


def _pack_service_data(clean_details, state):
    details = (clean_details or "").strip()
    done = (state or {}).get("done") or {}
    if not done:
        return details
    payload = json.dumps({"done": done}, separators=(",", ":"))
    if details:
        return f"{details}\n[[TRUEAPPS_S5:{payload}]]"
    return f"[[TRUEAPPS_S5:{payload}]]"


def _date_alert_info(target_date, today):
    if not target_date:
        return {
            "label": "No next date",
            "level": "muted",
            "icon": "fa-calendar-minus",
            "days": None,
            "category": "none",
        }
    diff = (target_date - today).days
    if diff < 0:
        overdue_days = abs(diff)
        day_word = "day" if overdue_days == 1 else "days"
        return {
            "label": f"{overdue_days} {day_word} overdue",
            "level": "danger",
            "icon": "fa-triangle-exclamation",
            "days": diff,
            "category": "overdue",
        }
    if diff == 0:
        return {
            "label": "Service today!",
            "level": "today",
            "icon": "fa-bell",
            "days": 0,
            "category": "due_soon",
        }
    if diff == 1:
        return {
            "label": "1 day to go",
            "level": "warning",
            "icon": "fa-clock",
            "days": 1,
            "category": "due_soon",
        }
    if diff <= DUE_SOON_DAYS:
        return {
            "label": f"{diff} days to go",
            "level": "warning",
            "icon": "fa-clock",
            "days": diff,
            "category": "due_soon",
        }
    if diff <= 45:
        return {
            "label": f"{diff} days to go",
            "level": "upcoming",
            "icon": "fa-calendar-check",
            "days": diff,
            "category": "upcoming",
        }
    return {
        "label": f"{diff} days to go",
        "level": "scheduled",
        "icon": "fa-calendar",
        "days": diff,
        "category": "scheduled",
    }


def _build_service_schedule(job, today):
    clean_details, state = _extract_service_data(job.maintenance_details)
    done_map = state.get("done", {})

    base_date = job.date
    items = []
    next_item = None

    for num in range(1, TOTAL_PLAN_SERVICES + 1):
        due_date = _add_months(base_date, num * 6) if base_date else None
        key = str(num)
        is_done = key in done_map
        completed_on_iso = done_map.get(key, "") if is_done else ""
        completed_on_display = ""
        if completed_on_iso:
            try:
                completed_on_display = dt_date.fromisoformat(completed_on_iso).strftime("%d %b %Y")
            except ValueError:
                completed_on_display = completed_on_iso

        if is_done:
            item_state = "done"
            state_label = "Completed"
            state_icon = "fa-circle-check"
            diff = None
        else:
            info = _date_alert_info(due_date, today)
            item_state = info["level"]
            state_label = info["label"]
            state_icon = info["icon"]
            diff = info["days"]

        item = {
            "num": num,
            "interval": _interval_label(num),
            "due_date": due_date,
            "due_date_iso": due_date.isoformat() if due_date else "",
            "due_date_display": due_date.strftime("%d %b %Y") if due_date else "Not set",
            "is_done": is_done,
            "completed_on_iso": completed_on_iso,
            "completed_on_display": completed_on_display,
            "state": item_state,
            "state_label": state_label,
            "state_icon": state_icon,
            "days": diff,
            "is_next": False,
        }
        if not is_done and next_item is None:
            item["is_next"] = True
            next_item = item
        items.append(item)

    completed_count = sum(1 for i in items if i["is_done"])
    all_done = completed_count == TOTAL_PLAN_SERVICES

    return {
        "items": items,
        "completed_count": completed_count,
        "total_count": TOTAL_PLAN_SERVICES,
        "progress_percent": int(round((completed_count / TOTAL_PLAN_SERVICES) * 100)),
        "next_item": next_item,
        "all_done": all_done,
        "clean_details": clean_details,
        "state": state,
    }


def _get_service_alert(job, today, schedule=None):
    if schedule is not None:
        if schedule["all_done"]:
            return {
                "label": "5-Yr Complete",
                "level": "done",
                "icon": "fa-trophy",
                "days": None,
                "category": "completed",
            }
        if job.status == "COMPLETED" and schedule["completed_count"] == 0:
            return {
                "label": "Completed",
                "level": "done",
                "icon": "fa-circle-check",
                "days": None,
                "category": "completed",
            }
        if schedule["completed_count"] > 0 and schedule["next_item"]:
            return _date_alert_info(schedule["next_item"]["due_date"], today)

    if job.status == "COMPLETED":
        return {
            "label": "Completed",
            "level": "done",
            "icon": "fa-circle-check",
            "days": None,
            "category": "completed",
        }

    return _date_alert_info(job.next_maintenance_date, today)


# ---------------- CUSTOMER AUTOCOMPLETE ----------------
def customer_search(request):
    query = (request.GET.get("q") or request.GET.get("term") or "").strip()

    if not query:
        return JsonResponse([], safe=False)

    customers = (
        Customer.objects.filter(name__icontains=query)
        .annotate(
            rank=Case(
                When(name__istartswith=query, then=0),
                default=1,
                output_field=IntegerField(),
            )
        )
        .order_by("rank", "name")[:15]
    )

    data = [
        {
            "id": c.id,
            "name": c.name,
            "place": c.place or "",
            "phone": c.phone or "",
        }
        for c in customers
    ]
    return JsonResponse(data, safe=False)


# ---------------- ENQUIRY ADD ----------------
def add_enquiry(request):

    if request.method == "POST":
        Job.objects.create(
            job_type="ENQUIRY",
            name=request.POST.get("name"),
            place=request.POST.get("place"),
            care_of=request.POST.get("care_of"),
            date=request.POST.get("date"),
        )
        return redirect("enquiry_list")

    return render(request, "job_management/add_enquiry.html")


# ---------------- MAINTENANCE ADD ----------------
def add_maintenance(request):

    if request.method == "POST":
        Job.objects.create(
            job_type="MAINTENANCE",
            name=request.POST.get("name"),
            place=request.POST.get("place"),
            date=request.POST.get("date"),
            maintenance_details=request.POST.get("details"),
        )
        return redirect("maintenance_list")

    return render(request, "job_management/add_maintenance.html")


from django.urls import reverse


def _find_service_duplicates(name, place, exclude_id=None):
    clean_name = (name or "").strip()
    clean_place = (place or "").strip()
    if not clean_name:
        return "none", []

    qs = Job.objects.filter(job_type="SERVICE", name__iexact=clean_name)
    if exclude_id:
        qs = qs.exclude(id=exclude_id)

    exact_matches = []
    same_name_matches = []
    for rec in qs.order_by("-date", "-id")[:10]:
        entry = {
            "id": rec.id,
            "name": rec.name,
            "place": rec.place,
            "date": rec.date.strftime("%d %b %Y") if rec.date else "",
            "view_url": reverse("view_service", args=[rec.id]),
        }
        if clean_place and (rec.place or "").strip().lower() == clean_place.lower():
            exact_matches.append(entry)
        else:
            same_name_matches.append(entry)

    if exact_matches:
        return "exact", exact_matches
    if same_name_matches:
        return "same_name", same_name_matches
    return "none", []


def check_service_duplicate(request):
    name = (request.GET.get("name") or "").strip()
    place = (request.GET.get("place") or "").strip()
    exclude_id_raw = (request.GET.get("exclude_id") or "").strip()
    exclude_id = int(exclude_id_raw) if exclude_id_raw.isdigit() else None

    status, matches = _find_service_duplicates(name, place, exclude_id=exclude_id)
    return JsonResponse({"status": status, "matches": matches})


# ---------------- SERVICE ADD ----------------
def add_service(request):

    if request.method == "POST":
        name = (request.POST.get("name") or "").strip()
        place = (request.POST.get("place") or "").strip()
        comp_date_str = (request.POST.get("date") or "").strip()
        next_date_str = (request.POST.get("next_date") or "").strip()
        details = request.POST.get("details")
        details = "" if details is None else details.strip()
        confirm_duplicate = request.POST.get("confirm_duplicate") == "1"

        if not next_date_str and comp_date_str:
            try:
                next_date_str = _add_months(dt_date.fromisoformat(comp_date_str), 6).isoformat()
            except ValueError:
                next_date_str = ""

        dup_status, dup_matches = _find_service_duplicates(name, place)
        if dup_status == "exact" and not confirm_duplicate:
            return render(request, "job_management/add_service.html", {
                "duplicate_matches": dup_matches,
                "form_data": {
                    "name": name,
                    "place": place,
                    "date": comp_date_str,
                    "next_date": next_date_str,
                    "details": details,
                },
            })

        Job.objects.create(
            job_type="SERVICE",
            name=name,
            place=place,
            date=comp_date_str,
            next_maintenance_date=next_date_str or None,
            maintenance_details=details,
        )
        return redirect("service_list")

    return render(request, "job_management/add_service.html")


# ---------------- LIST PAGES ----------------
from django.db.models import Q
from datetime import date

def enquiry_list(request):

    status_filter = request.GET.get("status")
    search_query = request.GET.get("q")

    jobs = Job.objects.filter(job_type="ENQUIRY")

    # SEARCH
    if search_query:
        jobs = jobs.filter(
            Q(name__icontains=search_query) |
            Q(place__icontains=search_query)
        )

    # STATUS FILTER
    if status_filter:
        jobs = jobs.filter(status=status_filter)

    # TODAY HIGHLIGHT
    today = date.today()

    total_count = Job.objects.filter(job_type="ENQUIRY").count()
    pending_count = Job.objects.filter(job_type="ENQUIRY",status="PENDING").count()
    completed_count = Job.objects.filter(job_type="ENQUIRY",status="COMPLETED").count()

    context = {
        "jobs": jobs,
        "today": today,
        "status_filter": status_filter,
        "search_query": search_query,
        "total_count": total_count,
        "pending_count": pending_count,
        "completed_count": completed_count,
    }

    return render(request,"job_management/enquiry_list.html",context)



def toggle_status(request, id):
    job = get_object_or_404(Job, id=id)

    if job.status == "PENDING":
        job.status = "COMPLETED"
    else:
        job.status = "PENDING"

    job.save()
    return redirect(request.META.get('HTTP_REFERER'))




from django.db.models import Q, Count
from datetime import date
import calendar


def maintenance_list(request):

    jobs = Job.objects.filter(job_type="MAINTENANCE")

    # ================= SEARCH =================
    search = request.GET.get("q")
    if search:
        jobs = jobs.filter(
            Q(name__icontains=search) |
            Q(place__icontains=search)
        )

    # ================= MONTH FILTER =================
    month = request.GET.get("month")
    if month:
        jobs = jobs.filter(date__month=month)

    # ================= STATUS FILTER =================
    status = request.GET.get("status")
    if status:
        jobs = jobs.filter(status=status)

    # ================= MONTH PENDING ALERT =================
    pending_summary = (
        Job.objects.filter(
            job_type="MAINTENANCE",
            status="PENDING"
        )
        .values("date__month")
        .annotate(total=Count("id"))
        .order_by("date__month")
    )

    month_pending = []
    for item in pending_summary:
        month_pending.append({
            "month": calendar.month_name[item["date__month"]],
            "count": item["total"]
        })

    # JAN → DEC dropdown data
    months = [(i, calendar.month_name[i]) for i in range(1, 13)]

    context = {
        "jobs": jobs.order_by("-date"),
        "month_pending": month_pending,
        "months": months,
        "selected_month": month,
        "selected_status": status,
        "search": search,
    }

    return render(
        request,
        "job_management/maintenance_list.html",
        context
    )


def delete_maintenance(request, id):

    job = get_object_or_404(Job, id=id)

    if request.method == "POST":
        job.delete()
        return redirect("maintenance_list")

    return render(
        request,
        "job_management/delete_maintenance.html",
        {"job": job}
    )


from django.shortcuts import render, redirect, get_object_or_404
from .models import Job


def edit_maintenance(request, id):

    job = get_object_or_404(
        Job,
        id=id,
        job_type="MAINTENANCE"
    )

    if request.method == "POST":

        job.name = request.POST.get("name")
        job.place = request.POST.get("place")
        job.date = request.POST.get("date")
        job.maintenance_details = request.POST.get("details")

        job.save()

        return redirect("maintenance_list")

    return render(
        request,
        "job_management/edit_maintenance.html",
        {"job": job}
    )

from django.shortcuts import render, get_object_or_404
from .models import Job


def view_maintenance(request, id):

    job = get_object_or_404(Job, id=id)

    # same customer previous maintenance history
    history = Job.objects.filter(
        job_type="MAINTENANCE",
        name=job.name,
        place=job.place
    ).order_by("-date")

    context = {
        "job": job,
        "history": history,
    }

    return render(
        request,
        "job_management/view_maintenance.html",
        context
    )




from django.db.models import Q
from datetime import date


def service_list(request):

    search = (request.GET.get("q") or "").strip()
    month = (request.GET.get("month") or "").strip()
    status = (request.GET.get("status") or "").strip()
    alert_filter = (request.GET.get("alert") or "").strip()

    today = date.today()
    soon_limit = today + timedelta(days=DUE_SOON_DAYS)

    all_services = Job.objects.filter(job_type="SERVICE")

    # SUMMARY STATS
    total_count = all_services.count()
    pending_count = all_services.filter(status="PENDING").count()
    completed_count = all_services.filter(status="COMPLETED").count()
    overdue_count = all_services.filter(
        status="PENDING",
        next_maintenance_date__lt=today,
    ).count()
    due_soon_count = all_services.filter(
        status="PENDING",
        next_maintenance_date__gte=today,
        next_maintenance_date__lte=soon_limit,
    ).count()

    # SEPARATE DUE-SOON (0..15 DAYS) & OVERDUE CHIPS so upcoming alerts are NEVER hidden!
    due_soon_qs = all_services.filter(
        status="PENDING",
        next_maintenance_date__gte=today,
        next_maintenance_date__lte=soon_limit,
    ).order_by("next_maintenance_date", "name")[:8]
    due_soon_services = []
    for svc in due_soon_qs:
        svc.alert = _date_alert_info(svc.next_maintenance_date, today)
        due_soon_services.append(svc)

    overdue_qs = all_services.filter(
        status="PENDING",
        next_maintenance_date__lt=today,
    ).order_by("next_maintenance_date", "name")[:8]
    overdue_services = []
    for svc in overdue_qs:
        svc.alert = _date_alert_info(svc.next_maintenance_date, today)
        overdue_services.append(svc)

    overdue_extra = max(0, overdue_count - len(overdue_services))
    due_soon_extra = max(0, due_soon_count - len(due_soon_services))

    # FILTERED QUERYSET
    services = all_services

    if search:
        services = services.filter(
            Q(name__icontains=search) |
            Q(place__icontains=search)
        )

    if month:
        services = services.filter(date__month=month)

    if status:
        services = services.filter(status=status)

    if alert_filter == "overdue":
        services = services.filter(
            status="PENDING",
            next_maintenance_date__lt=today,
        ).order_by("next_maintenance_date")
    elif alert_filter == "due_soon":
        services = services.filter(
            status="PENDING",
            next_maintenance_date__gte=today,
            next_maintenance_date__lte=soon_limit,
        ).order_by("next_maintenance_date")
    elif alert_filter == "upcoming":
        services = services.filter(
            status="PENDING",
            next_maintenance_date__gt=soon_limit,
        ).order_by("next_maintenance_date")
    else:
        services = services.order_by("-date", "-id")

    service_items = []
    for svc in services:
        schedule = _build_service_schedule(svc, today)
        svc.schedule = schedule
        svc.clean_details = schedule["clean_details"]
        svc.alert = _get_service_alert(svc, today, schedule=schedule)
        service_items.append(svc)

    previous_pending = all_services.filter(
        status="PENDING",
        date__month__lt=today.month,
    )

    context = {
        "services": service_items,
        "due_soon_services": due_soon_services,
        "overdue_services": overdue_services,
        "due_soon_extra": due_soon_extra,
        "overdue_extra": overdue_extra,
        "due_soon_days": DUE_SOON_DAYS,
        "previous_pending": previous_pending,
        "search": search,
        "month": month,
        "status": status,
        "alert_filter": alert_filter,
        "has_filters": bool(search or month or status or alert_filter),
        "total_count": total_count,
        "pending_count": pending_count,
        "completed_count": completed_count,
        "overdue_count": overdue_count,
        "due_soon_count": due_soon_count,
        "today": today,
    }

    return render(
        request,
        "job_management/service_list.html",
        context
    )


def view_service(request, id):

    job = get_object_or_404(Job, id=id)
    today = date.today()
    schedule = _build_service_schedule(job, today)
    job.clean_details = schedule["clean_details"]
    job.alert = _get_service_alert(job, today, schedule=schedule)

    history = Job.objects.filter(
        job_type="SERVICE",
        name=job.name,
        place=job.place
    ).exclude(id=job.id).order_by("-date")
    history_items = []
    for h in history:
        h_sched = _build_service_schedule(h, today)
        h.clean_details = h_sched["clean_details"]
        h.completed_count = h_sched["completed_count"]
        h.total_count = h_sched["total_count"]
        history_items.append(h)

    return render(
        request,
        "job_management/view_service.html",
        {
            "service": job,
            "job": job,
            "alert": job.alert,
            "schedule": schedule,
            "clean_details": schedule["clean_details"],
            "due_soon_days": DUE_SOON_DAYS,
            "history": history_items,
        }
    )


def edit_service(request, id):

    job = get_object_or_404(Job, id=id)
    today = date.today()

    if request.method == "POST":
        _, existing_state = _extract_service_data(job.maintenance_details)
        name = (request.POST.get("name") or "").strip()
        place = (request.POST.get("place") or "").strip()
        new_date_str = (request.POST.get("date") or "").strip()
        manual_next_str = (request.POST.get("next_date") or "").strip()
        clean_details = (request.POST.get("details") or "").strip()
        confirm_duplicate = request.POST.get("confirm_duplicate") == "1"

        dup_status, dup_matches = _find_service_duplicates(name, place, exclude_id=job.id)
        if dup_status == "exact" and not confirm_duplicate:
            schedule = _build_service_schedule(job, today)
            job.alert = _get_service_alert(job, today, schedule=schedule)
            return render(
                request,
                "job_management/edit_service.html",
                {
                    "job": job,
                    "service": job,
                    "alert": job.alert,
                    "schedule": schedule,
                    "clean_details": clean_details,
                    "due_soon_days": DUE_SOON_DAYS,
                    "duplicate_matches": dup_matches,
                    "form_data": {
                        "name": name,
                        "place": place,
                        "date": new_date_str,
                        "next_date": manual_next_str,
                        "details": clean_details,
                    },
                }
            )

        job.name = name
        job.place = place
        job.date = dt_date.fromisoformat(new_date_str)
        job.maintenance_details = _pack_service_data(clean_details, existing_state)

        # Recompute schedule with updated completion date while preserving done marks
        schedule = _build_service_schedule(job, today)

        if schedule["all_done"]:
            job.status = "COMPLETED"
            job.next_maintenance_date = None
        elif schedule["completed_count"] > 0 and schedule["next_item"]:
            job.status = "PENDING"
            job.next_maintenance_date = schedule["next_item"]["due_date"]
        else:
            job.next_maintenance_date = manual_next_str or (
                schedule["next_item"]["due_date"] if schedule["next_item"] else None
            )

        job.save()
        return redirect("service_list")

    schedule = _build_service_schedule(job, today)
    job.clean_details = schedule["clean_details"]
    job.alert = _get_service_alert(job, today, schedule=schedule)

    return render(
        request,
        "job_management/edit_service.html",
        {
            "job": job,
            "service": job,
            "alert": job.alert,
            "schedule": schedule,
            "clean_details": schedule["clean_details"],
            "due_soon_days": DUE_SOON_DAYS,
        }
    )


@require_POST
def toggle_service_schedule(request, id, num):
    job = get_object_or_404(Job, id=id, job_type="SERVICE")
    if num < 1 or num > TOTAL_PLAN_SERVICES:
        return JsonResponse({"ok": False, "error": "Invalid service number"}, status=400)

    today = date.today()
    clean_details, state = _extract_service_data(job.maintenance_details)
    done_map = state.setdefault("done", {})
    key = str(num)

    if key in done_map:
        done_map.pop(key, None)
        toggled_done = False
    else:
        done_map[key] = today.isoformat()
        toggled_done = True

    job.maintenance_details = _pack_service_data(clean_details, state)
    schedule = _build_service_schedule(job, today)

    if schedule["all_done"]:
        job.status = "COMPLETED"
        job.next_maintenance_date = None
    else:
        job.status = "PENDING"
        job.next_maintenance_date = schedule["next_item"]["due_date"] if schedule["next_item"] else None

    job.save()

    alert = _get_service_alert(job, today, schedule=schedule)
    serialized_items = [
        {
            "num": i["num"],
            "interval": i["interval"],
            "due_date_iso": i["due_date_iso"],
            "due_date_display": i["due_date_display"],
            "is_done": i["is_done"],
            "completed_on_display": i["completed_on_display"],
            "state": i["state"],
            "state_label": i["state_label"],
            "state_icon": i["state_icon"],
            "is_next": i["is_next"],
        }
        for i in schedule["items"]
    ]

    return JsonResponse({
        "ok": True,
        "toggled_num": num,
        "toggled_done": toggled_done,
        "completed_count": schedule["completed_count"],
        "total_count": schedule["total_count"],
        "progress_percent": schedule["progress_percent"],
        "all_done": schedule["all_done"],
        "status": job.status,
        "next_service_iso": job.next_maintenance_date.isoformat() if job.next_maintenance_date else "",
        "next_service_display": job.next_maintenance_date.strftime("%d %b %Y") if job.next_maintenance_date else "Completed",
        "alert": alert,
        "items": serialized_items,
    })


# ================= DELETE SERVICE =================
def delete_service(request, id):

    job = get_object_or_404(Job, id=id, job_type="SERVICE")

    if request.method == "POST":
        job.delete()
        return redirect("service_list")

    return render(
        request,
        "job_management/delete_service.html",
        {"service": job, "job": job}
    )





# ---------------- COMPLETE BUTTON ----------------
def mark_completed(request, id):
    job = get_object_or_404(Job, id=id)
    job.status = "COMPLETED"
    job.save()
    return redirect(request.META.get('HTTP_REFERER'))


from .models import Job, Reminder


def job_dashboard(request):

    # ================= JOB COUNTS =================
    enquiry_count = Job.objects.filter(
        job_type="ENQUIRY",
        status="PENDING"
    ).count()

    maintenance_count = Job.objects.filter(
        job_type="MAINTENANCE",
        status="PENDING"
    ).count()

    service_count = Job.objects.filter(
        job_type="SERVICE",
        status="PENDING"
    ).count()

    # ================= REMINDERS =================
    today = date.today()

    # total pending
    reminder_count = Reminder.objects.filter(
        is_completed=False
    ).count()

    # today reminders
    today_reminders = Reminder.objects.filter(
        reminder_date=today,
        is_completed=False
    ).order_by("reminder_date")

    # 🔴 overdue reminders
    overdue_count = Reminder.objects.filter(
        reminder_date__lt=today,
        is_completed=False
    ).count()

    context = {
        "enquiry_count": enquiry_count,
        "maintenance_count": maintenance_count,
        "service_count": service_count,
        "reminder_count": reminder_count,
        "today_reminders": today_reminders,
        "overdue_count": overdue_count,
        "today": today,
    }

    return render(
        request,
        "job_management/job_dashboard.html",
        context
    )





def edit_job(request, id):

    job = get_object_or_404(Job, id=id)

    if request.method == "POST":
        job.name = request.POST.get("name")
        job.place = request.POST.get("place")
        job.date = request.POST.get("date")
        job.save()

        return redirect("enquiry_list")

    return render(request, "job_management/edit_job.html", {"job": job})




def today_reminders(request):

    today = date.today()

    today_reminders = Reminder.objects.filter(
        reminder_date=today,
        is_completed=False
    ).order_by("reminder_date")

    return render(
        request,
        "job_management/today_reminders.html",
        {"today_reminders": today_reminders}
    )



def add_reminder(request):

    if request.method == "POST":

        title = request.POST.get("title")
        reminder_type = request.POST.get("reminder_type")
        reminder_date = request.POST.get("reminder_date")
        notes = request.POST.get("notes")

        Reminder.objects.create(
            title=title,
            reminder_type=reminder_type,
            reminder_date=reminder_date,
            notes=notes,
        )

        # save kazhinjal dashboard lek
        return redirect("job_dashboard")

    return render(request, "job_management/add_reminder.html")

from django.shortcuts import render, redirect, get_object_or_404
from .models import Reminder
from datetime import date



def complete_reminder(request, id):

    reminder = get_object_or_404(Reminder, id=id)
    reminder.is_completed = True
    reminder.save()

    return redirect("reminders")
def edit_reminder(request, id):

    reminder = get_object_or_404(Reminder, id=id)

    if request.method == "POST":
        reminder.title = request.POST.get("title")
        reminder.reminder_type = request.POST.get("reminder_type")
        reminder.reminder_date = request.POST.get("reminder_date")
        reminder.notes = request.POST.get("notes")
        reminder.save()

        return redirect("reminders")

    return render(
        request,
        "job_management/edit_reminder.html",
        {"r": reminder}
    )

def delete_reminder(request, id):

    reminder = get_object_or_404(Reminder, id=id)

    if request.method == "POST":
        reminder.delete()
        return redirect("reminders")

    return render(
        request,
        "job_management/delete_reminder.html",
        {"r": reminder}
    )


from django.shortcuts import get_object_or_404, redirect

def toggle_reminder_status(request, id):

    reminder = get_object_or_404(Reminder, id=id)

    reminder.is_completed = not reminder.is_completed
    reminder.save()

    return redirect("reminders")


from datetime import date

def reminder_list(request):

    today = date.today()

    pending_reminders = Reminder.objects.filter(
        is_completed=False
    ).order_by("reminder_date")

    completed_reminders = Reminder.objects.filter(
        is_completed=True
    ).order_by("-reminder_date")

    context = {
        "pending_reminders": pending_reminders,
        "completed_reminders": completed_reminders,
        "today": today,
    }

    return render(
        request,
        "job_management/reminder_list.html",
        context
    )


# ================= DELETE ENQUIRY =================
def delete_enquiry(request, id):
    job = get_object_or_404(Job, id=id, job_type="ENQUIRY")

    if request.method == "POST":
        job.delete()
        return redirect("enquiry_list")

    return render(
        request,
        "job_management/delete_enquiry.html",
        {"job": job}
    )
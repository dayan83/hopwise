"""Render saved passenger snapshots; no retrieval, state or timing calculations."""

from zoneinfo import ZoneInfo

import streamlit as st

from agent_presentation import DepartureSnapshot
from departure_presentation import passenger_time


def render_train_details(view: DepartureSnapshot):
    """Display exactly this turn's validated board, in its original order."""
    destination = view.destination if view.board_type == "destination_matches" else None
    st.subheader(f"{view.origin.stop_name} → {destination.stop_name}" if destination else
                 f"Departures from {view.origin.stop_name}")
    checked = view.retrieved_at_utc.astimezone(ZoneInfo("Australia/Melbourne"))
    count = len(view.services)
    noun = ("confirmed service" if destination else "departure") + ("" if count == 1 else "s")
    st.markdown(f"**{count} {noun} shown**  \n"
                f"Snapshot checked {checked:%a %d %b %Y}, "
                f"{passenger_time(checked, reference_time=checked)} "
                f"(Australia/Melbourne, {checked.tzname()}). Not automatically refreshed.")

    if view.passenger_search_description:
        st.info(view.passenger_search_description)
    if not view.services and not view.passenger_search_description:
        st.info("No confirmed matching services were returned for this lookup." if destination else
                "No departures were returned for this lookup.")

    for service in view.services:
        estimate = passenger_time(service.estimated_departure_utc, reference_time=view.retrieved_at_utc)
        schedule = passenger_time(service.scheduled_departure_utc, reference_time=view.retrieved_at_utc)
        with st.container(border=True, gap="xsmall"):
            time_column, platform_column = st.columns([3, 1], gap="small", vertical_alignment="center", wrap=True)
            with time_column:
                st.subheader(f"{estimate} (estimated)" if estimate else
                             f"Scheduled {schedule}" if schedule else "Departure time unavailable")
            with platform_column:
                st.write(f"Platform {service.platform_number}" if service.platform_number else "Platform unavailable.")
            st.write(service.service_label or "Service label unavailable.")
            secondary = []
            if not estimate:
                secondary.append("Real-time estimate unavailable.")
            secondary.append(service.passenger_delay_description)
            if estimate:
                secondary.append(f"Scheduled {schedule}" if schedule else "Scheduled time unavailable.")
            if destination and service.confirmed_destination_stop_id == destination.stop_id:
                secondary.append(f"Confirmed to stop at {destination.stop_name}.")
            st.markdown("  \n".join(secondary))

    # The snapshot contains only the existing main notice selection. Do not
    # reconstruct notices from IDs or interpret an empty selection as all-clear.
    for notice in view.notices:
        qualification = ("Journey-relevant notice — effect on a specific train is not confirmed."
                         if notice.category == "journey_relevant" else
                         "Potentially serious notice — relevance and service impact remain uncertain.")
        status = f"Reported notice status: {notice.disruption_status}" if notice.disruption_status else None
        st.warning("  \n".join(part for part in (notice.title, qualification, status, notice.description) if part))

    if any(service.unresolved_disruption_ids for service in view.services):
        st.info("Some associated disruption notice details are unavailable; this does not establish that there are no disruptions.")

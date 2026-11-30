"""Render saved passenger snapshots; no retrieval, state or timing calculations."""

from zoneinfo import ZoneInfo

import streamlit as st

from agent_presentation import DepartureSnapshot
from departure_presentation import passenger_time, search_presentation
from card_presentation import DELAY_BAND_HELP, delay_indicator


def render_board_header(view: DepartureSnapshot):
    destination = view.destination if view.board_type == "destination_matches" else None
    st.subheader(f"{view.origin.stop_name} → {destination.stop_name}" if destination else
                 f"Departures from {view.origin.stop_name}")
    checked = view.retrieved_at_utc.astimezone(ZoneInfo("Australia/Melbourne"))
    count = len(view.services)
    noun = ("confirmed train" if destination else "departure") + ("" if count == 1 else "s")
    summary = f"{count} {noun}" + ("" if destination else " shown")
    # Always include the original date/year, even on a later Streamlit rerun.
    st.markdown(f"**{summary}** · Checked {checked:%d %b %Y}, "
                f"{passenger_time(checked, reference_time=checked)}")
    if view.departure_window is not None:
        st.write(view.departure_window.description)

    presentation = view.search_presentation
    if presentation is None:
        # Legacy snapshots have no detailed display classification. Use their
        # typed status/count/timestamps; never inspect their old warning prose.
        presentation = search_presentation(returned_count=count, requested_count=view.requested_count,
            partial=view.status == "partial", missing_times=sum(
                row.scheduled_departure_utc is None and row.estimated_departure_utc is None
                for row in view.services))
    if presentation.coverage_caption:
        st.caption(presentation.coverage_caption)
    if presentation.information_warning:
        st.warning(presentation.information_warning, icon=":material/warning:")


def render_board_footer(view: DepartureSnapshot):
    estimate_help = ("Est. = real-time estimate; times may change. " if any(
        service.estimated_departure_utc is not None for service in view.services) else "")
    st.caption(estimate_help + "Snapshot · Not automatically refreshed.")


def render_train_details(view: DepartureSnapshot, *, include_header=True):
    """Display exactly this turn's validated board, in its original order."""
    if include_header:
        render_board_header(view)
    destination = view.destination if view.board_type == "destination_matches" else None
    if not view.services:
        st.info("No confirmed matching services were returned for this lookup." if destination else
                "No departures were returned for this lookup.")

    for service in view.services:
        estimate = passenger_time(service.estimated_departure_utc, reference_time=view.retrieved_at_utc)
        schedule = passenger_time(service.scheduled_departure_utc, reference_time=view.retrieved_at_utc)
        with st.container(border=True, gap="xsmall"):
            time_column, platform_column = st.columns([3, 1], gap="small", vertical_alignment="center", wrap=True)
            with time_column:
                st.subheader(f"{estimate} · Est." if estimate else
                             f"Scheduled {schedule}" if schedule else "Departure time unavailable")
            with platform_column:
                st.write(f"Platform {service.platform_number}" if service.platform_number else "Platform unavailable.")
            st.write(service.service_label or "Service label unavailable.")
            secondary = []
            if not estimate:
                secondary.append("Real-time estimate unavailable.")
            indicator = delay_indicator(service.delay_seconds, service.delay_status) if estimate and schedule else None
            if indicator is not None:
                st.badge(indicator.label, color=indicator.color, icon=indicator.icon, help=DELAY_BAND_HELP)
            if estimate:
                secondary.append(f"Scheduled {schedule}" if schedule else "Scheduled time unavailable.")
            if destination and service.confirmed_destination_stop_id == destination.stop_id:
                secondary.append(f"Confirmed to stop at {destination.stop_name}.")
            st.markdown("  \n".join(secondary))

    render_board_footer(view)
    render_board_notices(view)


def render_board_notices(view: DepartureSnapshot):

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

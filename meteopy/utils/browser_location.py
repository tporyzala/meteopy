import streamlit as st


lookup_position = st.components.v2.component(
    'meteopy_browser_location',
    js="""
    let lookup;

    export default function ({ setStateValue }) {
        lookup ??= new Promise(resolve => {
            if (!navigator.geolocation) {
                resolve({});
                return;
            }
            navigator.geolocation.getCurrentPosition(
                ({ coords }) => resolve({ lat: coords.latitude, lng: coords.longitude }),
                () => resolve({}),
                { timeout: 5000, maximumAge: 60000 }
            );
        }).catch(() => ({}));

        let active = true;
        lookup.then(position => {
            if (active) setStateValue("position", position);
        });
        return () => { active = false; };
    }
    """,
)


def get_browser_location():
    if 'browser_location' not in st.session_state:
        position = lookup_position(
            key='browser_location_lookup', on_position_change=lambda: None,
        ).get('position')
        if position is not None:
            if not isinstance(position, dict):
                position = {}
            lat, lng = position.get('lat'), position.get('lng')
            valid = (
                isinstance(lat, (float, int)) and -90 <= lat <= 90
                and isinstance(lng, (float, int)) and -180 <= lng <= 180
            )
            st.session_state['browser_location'] = (lat, lng) if valid else None
    return st.session_state.get('browser_location')

WITH demo_events (name, description, location, event_date) AS (
    VALUES
        (
            'Les Nuits de la Seine',
            U&'Une soir\00E9e pop et \00E9lectro au c\0153ur de Paris.',
            'La Cigale, Paris',
            TIMESTAMPTZ '2027-01-15 20:00:00+01'
        ),
        (
            U&'Rock au bord du Rh\00F4ne',
            U&'Trois groupes sur sc\00E8ne pour une soir\00E9e rock.',
            'Le Transbordeur, Lyon',
            TIMESTAMPTZ '2027-02-20 20:30:00+01'
        ),
        (
            U&'Jazz sous les \00E9toiles',
            U&'Une soir\00E9e jazz dans une salle intimiste.',
            'Le Rocher de Palmer, Bordeaux',
            TIMESTAMPTZ '2027-03-13 19:00:00+01'
        )
)
INSERT INTO events (name, description, location, event_date, status)
SELECT demo.name, demo.description, demo.location, demo.event_date, 'published'
FROM demo_events AS demo
WHERE NOT EXISTS (
    SELECT 1
    FROM events AS existing
    WHERE existing.name = demo.name
      AND existing.location = demo.location
      AND existing.event_date = demo.event_date
);

WITH demo_tickets (event_name, event_date, name, price, quantity_total) AS (
    VALUES
        ('Les Nuits de la Seine', TIMESTAMPTZ '2027-01-15 20:00:00+01', 'Fosse', 34.00, 120),
        ('Les Nuits de la Seine', TIMESTAMPTZ '2027-01-15 20:00:00+01', 'Balcon', 48.00, 60),
        (U&'Rock au bord du Rh\00F4ne', TIMESTAMPTZ '2027-02-20 20:30:00+01', 'Fosse', 29.00, 150),
        (U&'Rock au bord du Rh\00F4ne', TIMESTAMPTZ '2027-02-20 20:30:00+01', 'Pass VIP', 65.00, 30),
        (U&'Jazz sous les \00E9toiles', TIMESTAMPTZ '2027-03-13 19:00:00+01', 'Placement libre', 22.00, 100),
        (U&'Jazz sous les \00E9toiles', TIMESTAMPTZ '2027-03-13 19:00:00+01', U&'Carr\00E9 premium', 39.00, 40)
)
INSERT INTO tickets (event_id, name, price, quantity_total)
SELECT events.id, demo.name, demo.price, demo.quantity_total
FROM demo_tickets AS demo
JOIN events
  ON events.name = demo.event_name
 AND events.event_date = demo.event_date
WHERE NOT EXISTS (
    SELECT 1
    FROM tickets AS existing
    WHERE existing.event_id = events.id
      AND existing.name = demo.name
);

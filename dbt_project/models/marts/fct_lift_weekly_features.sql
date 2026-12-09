{{
  config(
    materialized='external',
    location='s3://{{ var("s3_bucket") }}/transformed/fct_lift_weekly_features'
  )
}}

-- Grain: one row per lift per Monday week, up to the last complete week

with lift_map as (
    select
        t.exercise_name,
        t.lift,
        t.is_comp
    from (
        values
        ('Squat (Barbell)', 'squat', true),
        ('Low Bar Squat', 'squat', true),
        ('High Bar Squat', 'squat', false),
        ('Safety Squat Bar', 'squat', false),
        ('Front Squat', 'squat', false),
        ('Paused Squats', 'squat', false),
        ('Bench Press (Barbell)', 'bench', true),
        ('Paused Bench Press (Barbell)', 'bench', true),
        ('Mid Grip Bench Press', 'bench', false),
        ('Bench Press - Close Grip (Barbell)', 'bench', false),
        ('Close Grip Bench Press', 'bench', false),
        ('3 Count Spoto Bench Press (Barbell)', 'bench', false),
        ('Board Bench Press', 'bench', false),
        ('Tempo Bench (3-1-X)', 'bench', false),
        ('Deadlift (Barbell)', 'deadlift', true),
        ('Sumo Deadlift', 'deadlift', true),
        ('Paused Deadlift', 'deadlift', false),
        ('Deficit Deadlift (Barbell)', 'deadlift', false),
        ('3 Count To Knees Deadlifts', 'deadlift', false)
    ) as t (exercise_name, lift, is_comp)
),

lift_sets as (
    select
        s.workout_date::date as workout_date,
        s.exercise_name,
        m.lift,
        -- Sumo was logged as Deadlift (Barbell) until 2023; after that it means conventional.
        m.is_comp and not (s.exercise_name = 'Deadlift (Barbell)' and s.workout_date::date >= date '2023-01-01') as is_comp,
        s.reps,
        case when s.reps = 1 then s.weight_kg else s.weight_kg * (1 + s.reps / 30.0) end as e1rm
    from {{ ref('fct_workout_sets') }} as s
    inner join lift_map as m on s.exercise_name = m.exercise_name
    where s.set_type in ('normal', 'failure') and s.weight_kg > 0 and s.reps > 0
),

day_best as (
    select
        exercise_name,
        workout_date,
        max(e1rm) as best_e1rm
    from lift_sets
    group by exercise_name, workout_date
),

reference as (
    select
        exercise_name,
        workout_date,
        max(best_e1rm) over (
            partition by exercise_name
            order by workout_date - date '1970-01-01'
            range between 83 preceding and current row
        ) as ref_e1rm
    from day_best
),

graded_sets as (
    select
        l.lift,
        l.workout_date,
        l.is_comp,
        l.reps,
        l.e1rm,
        l.e1rm >= 0.8 * r.ref_e1rm as is_hard
    from lift_sets as l
    inner join reference as r
        on l.exercise_name = r.exercise_name and l.workout_date = r.workout_date
),

weeks as (
    select
        unnest(generate_series(
            (select date_trunc('week', min(workout_date))::date from lift_sets),
            date_trunc('week', timezone('{{ var("timezone") }}', now())::date)::date - 7,
            interval 7 day
        ))::date as week
),

spine as (
    select
        l.lift,
        w.week
    from (select distinct lift from lift_map) as l
    cross join weeks as w
),

lift_weeks as (
    select
        lift,
        date_trunc('week', workout_date)::date as week,
        count(distinct workout_date) as days,
        count(*) as working_sets,
        count_if(is_hard)::bigint as hard_sets,
        sum(case when is_hard then reps end)::bigint as hard_reps,
        count_if(is_hard and reps = 1)::bigint as hard_singles,
        max(case when is_comp and reps <= 6 then e1rm end) as top_e1rm
    from graded_sets
    group by lift, date_trunc('week', workout_date)::date
),

session_weeks as (
    select
        date_trunc('week', workout_date::date)::date as week,
        count(distinct workout_date::date) as sessions
    from {{ ref('fct_workouts') }}
    group by date_trunc('week', workout_date::date)::date
),

daily_weeks as (
    select
        date_trunc('week', date::date)::date as week,
        avg(sleep_hours) as sleep_h,
        avg(hrv_ms) as hrv_ms,
        avg(protein_g) as protein_g,
        avg(logged_calories) as kcal,
        avg(weight_kg) as weight_kg
    from {{ ref('fct_daily_summary') }}
    group by date_trunc('week', date::date)::date
),

blocks as (
    select
        try_cast(regexp_extract(workout_name, '^Block (\d+)', 1) as int) as block,
        min(workout_date::date) as block_start
    from {{ ref('fct_workouts') }}
    where regexp_matches(workout_name, '^Block \d+')
    group by try_cast(regexp_extract(workout_name, '^Block (\d+)', 1) as int)
),

weekly as (
    select
        sp.lift,
        sp.week,
        (
            select b.block
            from blocks as b
            where b.block_start <= sp.week + 6
            order by b.block_start desc, b.block desc
            limit 1
        ) as block,
        coalesce(lw.days, 0) as days,
        coalesce(lw.working_sets, 0) as working_sets,
        coalesce(lw.hard_sets, 0) as hard_sets,
        coalesce(lw.hard_reps, 0) as hard_reps,
        coalesce(lw.hard_singles, 0) as hard_singles,
        lw.top_e1rm,
        coalesce(sw.sessions, 0) as sessions,
        dw.sleep_h,
        dw.hrv_ms,
        dw.protein_g,
        dw.kcal,
        dw.weight_kg
    from spine as sp
    left join lift_weeks as lw on sp.lift = lw.lift and sp.week = lw.week
    left join session_weeks as sw on sp.week = sw.week
    left join daily_weeks as dw on sp.week = dw.week
),

rolling as (
    select
        *,
        sum(days) over w4 / 4.0 as days_pw_4w,
        sum(hard_sets) over w4 / 4.0 as hard_sets_pw_4w,
        sum(working_sets) over w4 / 4.0 as working_sets_pw_4w,
        sum(hard_reps) over w4 / nullif(sum(hard_sets) over w4, 0) as hard_reps_avg_4w,
        sum(hard_singles) over w4 / nullif(sum(hard_sets) over w4, 0) as singles_share_4w,
        sum(sessions) over w4 / 4.0 as sessions_pw_4w,
        avg(sleep_h) over w4 as sleep_h_4w,
        avg(hrv_ms) over w4 as hrv_ms_4w,
        avg(protein_g) over w4 as protein_g_4w,
        avg(kcal) over w4 as kcal_4w,
        avg(weight_kg) over w4
        - avg(weight_kg) over (
            partition by lift
            order by week rows between 7 preceding and 4 preceding
        ) as bw_change_4w_kg,
        max(top_e1rm) over (
            partition by lift
            order by week rows between 5 preceding and current row
        ) as best_6w
    from weekly
    window w4 as (
        partition by lift
        order by week rows between 3 preceding and current row
    )
)

select
    *,
    (best_6w / lag(best_6w, 8) over w - 1) * 100 as gain_prev_8w_pct,
    (lead(best_6w, 8) over w / best_6w - 1) * 100 as gain_next_8w_pct
from rolling
window w as (
    partition by lift
    order by week
)

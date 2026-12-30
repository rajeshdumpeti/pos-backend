# Food (contract 1.0)

What somebody ate, with calories, protein, carbs, fat and fiber. Approved by the founder on
2026-12-30. Built on `feat/food`.

## Off switch

`FOOD_ENABLED` (`true` or `false`, default `false`). When it is off, every Food route answers 404
`food_not_enabled` after sign-in. Turning it off hides the feature and keeps the data.

## Rules

- **Goals come first.** Calories (1,200 to 6,000), protein (20 to 300 g) and fiber (5 to 80 g) must
  be set before anything is logged (409 `food_goals_missing`). Carbs and fat have no goal. A calorie
  goal under 1,200 is refused here and by the database, because it needs a doctor.
- **An entry keeps its own numbers.** Name, unit and nutrients are copied into it, so a better food
  list, a changed own food or a deleted one never changes the past.
- **Unknown is not zero.** A nutrient is `null` when nobody knows it.
- Nutrients are whole numbers for **one unit**: energy in calories (1 kcal is 1000), the rest in
  milligrams. `quantity_milli` says how many units (1500 is one and a half).
- `numbers_from` says where the numbers come from: `list`, `estimate`, `label` or `own`.
- Days go back 31 days, and one day ahead for a phone whose clock is wrong or who just flew.
- The phone makes the IDs. Sending the same food again saves it once. `is_new: false` changes food
  that is there and answers 404 `food_entry_not_found` when it was deleted on another phone.
- Several foods are saved together or not at all. Limits: 30 in one request, 80 a day, 300 own foods,
  60 saved meals.
- `avoided` is only for ideas. It is not an allergy check.

## Endpoints

| Method and path                         | Purpose                                             |
| --------------------------------------- | --------------------------------------------------- |
| `GET /api/v1/food?timezone=`            | Goals, the last 14 days, own foods and saved meals  |
| `DELETE /api/v1/food`                   | Delete everything about food, also the goals        |
| `GET /api/v1/food/entries?start_date=&end_date=` | Up to 31 days                              |
| `PUT /api/v1/food/entries`              | Add or change food                                  |
| `DELETE /api/v1/food/entries/{id}`      | Delete one food                                     |
| `PUT /api/v1/food/settings`             | Goals, hide calories, what is not eaten, favorites  |
| `PUT, DELETE /api/v1/food/own-foods/{id}` | A food with the person's own numbers              |
| `PUT, DELETE /api/v1/food/meals/{id}`   | A saved meal                                        |

## Data and privacy

Four new tables (`0019_food`): `food_settings`, `food_entries`, `food_own_foods`,
`food_saved_meals`. All are owned by the account and removed with it. What somebody eats is personal
health data, so logs carry an operation name and a request ID only. The privacy policy must mention
food, goals and what is not eaten before anyone else uses Food.

## Not built yet

Packaged brands (search on the server), Food in Review and in the summary before deleting an account.

## Reverting

Before merge: delete the branch. After merge: set `FOOD_ENABLED=false`. To remove it fully, run
`alembic downgrade 0018_onboarding_about_you` (this deletes all food data), then revert the merge.

# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Keys of the user-role listing index (UserRolesByCreatedOnGSI on the user-roles table).

Every user-role row carries two attributes the listing index is built on:

* `allListPartition`, the constant partition value `USER_ROLE_LIST_PARTITION`;
* `userListKey`, the sort value `<createdOn>#<userId>` of the USER the row belongs to.

All rows of one user carry the same `userListKey`, so the index lists a user's rows next to each
other and in the order the listing returns users: by the user's `createdOn`, then `userId`. The
user's `createdOn` is that of the first of its rows by role name (`""` when that row has none), the
value the listing has always grouped on; a later role added to the user takes the user's existing key
rather than its own creation time, so the user keeps its place in the order.
"""

from typing import Any, Dict, Iterable, Optional

USER_ROLE_LIST_INDEX_NAME = "UserRolesByCreatedOnGSI"
USER_ROLE_LIST_PARTITION_ATTRIBUTE = "allListPartition"
USER_ROLE_LIST_KEY_ATTRIBUTE = "userListKey"
USER_ROLE_LIST_PARTITION = "userRole"
#: Attributes that exist only for the index; never part of an authorization object or a response.
USER_ROLE_LIST_PRIVATE_ATTRIBUTES = (USER_ROLE_LIST_PARTITION_ATTRIBUTE, USER_ROLE_LIST_KEY_ATTRIBUTE)


def user_list_key(created_on: Optional[str], user_id: str) -> str:
    """The index sort value of a user whose listing `createdOn` is `created_on`."""
    return f"{created_on or ''}#{user_id}"


def split_user_list_key(key: str, user_id: str):
    """(createdOn, userId) of `key`, which was built for `user_id`."""
    suffix = f"#{user_id}"
    return (key[:-len(suffix)] if key.endswith(suffix) else key), user_id


def key_for_user_rows(rows: Iterable[Dict[str, Any]], user_id: str, new_created_on: str) -> str:
    """The `userListKey` for a row about to be written for `user_id`.

    `rows` are the user's existing rows as plain dicts, in role-name order. The user's current key is
    reused; a user whose rows have none yet takes the key its first row's `createdOn` gives (what the
    listing has always used), and a user with no rows at all takes `new_created_on`.
    """
    rows = list(rows)
    for row in rows:
        if row.get(USER_ROLE_LIST_KEY_ATTRIBUTE):
            return row[USER_ROLE_LIST_KEY_ATTRIBUTE]
    if rows:
        return user_list_key(rows[0].get("createdOn"), user_id)
    return user_list_key(new_created_on, user_id)


def with_list_attributes(item: Dict[str, Any], key: str) -> Dict[str, Any]:
    """`item` with the two index attributes set."""
    return dict(item, **{USER_ROLE_LIST_PARTITION_ATTRIBUTE: USER_ROLE_LIST_PARTITION,
                         USER_ROLE_LIST_KEY_ATTRIBUTE: key})

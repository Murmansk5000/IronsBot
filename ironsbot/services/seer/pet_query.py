# SPDX-License-Identifier: MIT
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Literal

from ironsbot.integrations.seer_data.skin_image_resolution import (
    load_skin_image_resolutions,
)
from ironsbot.integrations.seer_data.skin_price_repository import load_skin_details
from ironsbot.services.seer.data import PublishedDataIncompleteError
from ironsbot.services.seer.images import ImageSourceError, fetch_optional_image
from ironsbot.services.seer.query_result import (
    QueryChoice,
    QueryReply,
    QueryResult,
)
from ironsbot.services.seer.render_crash_report import render_crash_marker

if TYPE_CHECKING:
    from seerapi_models import PetORM, PetSkinORM

    from ironsbot.core.outbound import ExecutionIdentity
    from ironsbot.services.seer.data import SeerDataAccess
    from ironsbot.services.seer.images import ImageFailureReporter, SeerImageSource

logger = logging.getLogger(__name__)
PET_PROMPT_MAX_ITEMS = 20
PetInfoRenderer = Callable[..., Awaitable[bytes]]


@dataclass(frozen=True, slots=True)
class PetImageSelection:
    resource_id: int
    name: str
    skin_id: int | None = None
    head_resource_id: int | None = None


@dataclass(frozen=True, slots=True)
class PetSelection:
    pet_id: int
    name: str
    resource_id: int


class PetQueryService:
    def __init__(
        self,
        data: SeerDataAccess,
        images: SeerImageSource,
        render_info: PetInfoRenderer,
        image_failure_reporter: ImageFailureReporter | None = None,
    ) -> None:
        self._data = data
        self._images = images
        self._render_info = render_info
        self._image_failure_reporter = image_failure_reporter

    async def search_image(
        self,
        arg: str,
    ) -> QueryResult[PetImageSelection]:
        return await self._search_image(arg, self._build_image_reply)

    async def search_avatar(self, arg: str) -> QueryResult[PetImageSelection]:
        return await self._search_image(arg, self._build_avatar_reply)

    async def _search_image(
        self,
        arg: str,
        build_reply: Callable[[PetImageSelection], Awaitable[QueryReply]],
    ) -> QueryResult[PetImageSelection]:
        with self._data.pet_and_skins(arg) as values:
            pets, skins = values
            choices = self._image_choices(pets, skins)
        if not arg.strip() or not choices:
            return QueryResult()
        if len(choices) == 1:
            return QueryResult(reply=await build_reply(choices[0].value))
        if len(choices) > PET_PROMPT_MAX_ITEMS:
            exact = self._single_character_match(arg, choices)
            if exact is not None:
                return QueryResult(reply=await build_reply(exact.value))
            return QueryResult(
                message=(f"重名超过{PET_PROMPT_MAX_ITEMS}个，请重新检索关键词：")
            )
        return QueryResult(choices=choices)

    async def select_image(
        self,
        selection: PetImageSelection,
    ) -> QueryResult[object]:
        return QueryResult(reply=await self._build_image_reply(selection))

    async def search_info(
        self, arg: str, *, execution_identity: ExecutionIdentity | None = None
    ) -> QueryResult[int]:
        return await self._search_pet(
            arg, partial(self._build_info_reply, execution_identity=execution_identity)
        )

    async def _search_pet(
        self,
        arg: str,
        build_reply: Callable[[PetSelection], Awaitable[QueryReply]],
    ) -> QueryResult[int]:
        with self._data.resolve(self._data.pet, arg) as values:
            pets = tuple(
                PetSelection(int(pet.id), str(pet.name), int(pet.resource_id))
                for pet in values
            )
            if not arg.strip() or not pets:
                return QueryResult()
            if len(pets) == 1:
                selected = pets[0]
            elif len(pets) > PET_PROMPT_MAX_ITEMS:
                exact = next(
                    (pet for pet in pets if len(arg) == 1 and pet.name == arg),
                    None,
                )
                if exact is not None:
                    selected = exact
                else:
                    return QueryResult(
                        message=(
                            f"重名超过{PET_PROMPT_MAX_ITEMS}个，请重新检索关键词："
                        )
                    )
            else:
                return QueryResult(
                    choices=tuple(
                        QueryChoice(pet.name, str(pet.pet_id), pet.pet_id)
                        for pet in pets
                    )
                )
        return QueryResult(reply=await build_reply(selected))

    async def select_info(
        self, pet_id: int, *, execution_identity: ExecutionIdentity | None = None
    ) -> QueryResult[object]:
        with self._data.get(self._data.pet, pet_id) as pet:
            if pet is None:
                return QueryResult(
                    message=(f"❌未找到精灵 {pet_id}（这是一个bug，请反馈给开发者）")
                )
            selected = PetSelection(
                int(pet.id),
                str(pet.name),
                int(pet.resource_id),
            )
        return QueryResult(
            reply=await self._build_info_reply(
                selected, execution_identity=execution_identity
            )
        )

    async def select_avatar(self, selection: PetImageSelection) -> QueryResult[object]:
        return QueryResult(reply=await self._build_avatar_reply(selection))

    async def _build_avatar_reply(self, selection: PetImageSelection) -> QueryReply:
        head_resource_id = self._image_resource_id(selection, kind="head")
        if head_resource_id <= 0:
            return QueryReply(
                leading_text=f"【{selection.name}】（{selection.resource_id}）",
                image_error="❌该经典皮肤的头像资源未解析。",
                complete=False,
            )
        image = await fetch_optional_image(
            self._images,
            "pet_head",
            str(head_resource_id),
            self._image_failure_reporter,
        )
        return QueryReply(
            leading_text=f"【{selection.name}】（{selection.resource_id}）",
            image=image.data,
            image_error=image.error,
            complete=image.data is not None,
        )

    async def _build_image_reply(
        self,
        selection: PetImageSelection,
    ) -> QueryReply:
        body_resource_id = self._image_resource_id(selection, kind="body")

        image_data: bytes | None = None
        image_error = ""
        if body_resource_id > 0:
            image = await fetch_optional_image(
                self._images,
                "pet_body",
                str(body_resource_id),
                self._image_failure_reporter,
            )
            image_data = image.data
            image_error = image.error
        elif selection.skin_id is not None:
            image_error = "❌该经典皮肤的立绘资源未解析。"
        text = f"💎【{selection.name}】\n"
        try:
            with self._data.query(
                partial(load_skin_details, resource_id=selection.resource_id)
            ) as details:
                if details is not None:
                    text += (
                        f"所属精灵：{details.pet_name}\n"
                        f"所属系列：{details.series_name}\n"
                    )
                    if details.card_price:
                        text += f"礼卡价格：{details.card_price}\n"
                    text += details.price_lines
        except PublishedDataIncompleteError as error:
            logger.error(
                "skin data is incomplete: resource_id=%s component=%s",
                selection.resource_id,
                error.component,
                exc_info=True,
            )
            return QueryReply(
                text=text,
                image=image_data,
                image_error="皮肤资料数据不完整，价格信息暂时无法展示。",
                complete=False,
            )
        return QueryReply(
            text=text,
            image=image_data,
            image_error=image_error,
            complete=True,
        )

    def _image_resource_id(
        self, selection: PetImageSelection, *, kind: Literal["head", "body"]
    ) -> int:
        base_resource_id = selection.resource_id
        if kind == "head" and selection.head_resource_id:
            base_resource_id = selection.head_resource_id
        if selection.skin_id is None:
            return base_resource_id
        with self._data.query(
            partial(load_skin_image_resolutions, skin_ids=(selection.skin_id,))
        ) as resolutions:
            resolution = resolutions.get(selection.skin_id)
        if resolution is None:
            return base_resource_id
        resolved_resource_id = (
            resolution.head_resource_id
            if kind == "head"
            else resolution.body_resource_id
        )
        if kind == "head":
            return resolved_resource_id or base_resource_id
        return resolved_resource_id

    async def _build_info_reply(
        self, pet: PetSelection, *, execution_identity: ExecutionIdentity | None = None
    ) -> QueryReply:
        pet_id = pet.pet_id
        pet_name = pet.name
        logger.info(
            "rendering pet info image: pet_id=%s pet_name=%s",
            pet_id,
            pet_name,
        )
        try:
            with render_crash_marker(
                operation="pet_info_render",
                pet_id=pet_id,
                pet_name=pet_name,
                resource_id=pet_id,
            ):
                image = (
                    await self._render_info(
                        pet_id, execution_identity=execution_identity
                    )
                    if execution_identity
                    else await self._render_info(pet_id)
                )
        except ImageSourceError as error:
            logger.warning(
                "pet info asset fetch failed: pet_id=%s error=%s", pet_id, error
            )
            return QueryReply(
                leading_text=f"【{pet_name}】（{pet_id}）",
                image_error="精灵图片素材获取失败，暂时无法生成资料图。",
                complete=False,
            )
        except PublishedDataIncompleteError as error:
            logger.error(
                "pet info data is incomplete: pet_id=%s component=%s",
                error.entity_id,
                error.component,
                exc_info=True,
            )
            return QueryReply(
                leading_text=f"【{pet_name}】（{pet_id}）",
                image_error="精灵资料数据不完整，暂时无法生成资料图。",
                complete=False,
            )
        logger.info(
            "rendered pet info image: pet_id=%s pet_name=%s bytes=%s",
            pet_id,
            pet_name,
            len(image),
        )
        return QueryReply(
            image=image,
            complete=True,
        )

    @staticmethod
    def _image_choices(
        pets: Iterable[PetORM],
        skins: Iterable[PetSkinORM],
    ) -> tuple[QueryChoice[PetImageSelection], ...]:
        resource_ids: set[int] = set()
        choices: list[QueryChoice[PetImageSelection]] = []
        for pet in pets:
            if pet.id not in resource_ids:
                resource_ids.add(pet.id)
                choices.append(
                    QueryChoice(
                        pet.name,
                        str(pet.id),
                        PetImageSelection(
                            pet.id,
                            pet.name,
                            head_resource_id=int(pet.resource_id),
                        ),
                    )
                )
            for skin in pet.skins:
                if skin.resource_id in resource_ids:
                    continue
                resource_ids.add(skin.resource_id)
                choices.append(
                    QueryChoice(
                        skin.name,
                        str(skin.resource_id),
                        PetImageSelection(
                            skin.resource_id,
                            skin.name,
                            int(getattr(skin, "id", 0) or 0) or None,
                        ),
                        is_sub_choice=True,
                    )
                )
        for skin in skins:
            if skin.resource_id in resource_ids:
                continue
            resource_ids.add(skin.resource_id)
            choices.append(
                QueryChoice(
                    skin.name,
                    f"所属精灵：{skin.pet.name}",
                    PetImageSelection(
                        skin.resource_id,
                        skin.name,
                        int(getattr(skin, "id", 0) or 0) or None,
                    ),
                )
            )
        return tuple(choices)

    @staticmethod
    def _single_character_match(
        arg: str,
        choices: Iterable[QueryChoice[PetImageSelection]],
    ) -> QueryChoice[PetImageSelection] | None:
        if len(arg) != 1:
            return None
        return next((choice for choice in choices if choice.name == arg), None)

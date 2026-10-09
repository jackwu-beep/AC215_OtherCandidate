from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Identifier = Annotated[str, Field(min_length=1, pattern=r'^[A-Za-z0-9][A-Za-z0-9_.-]*$')]
Text = Annotated[str, Field(min_length=1)]
Sha256 = Annotated[str, Field(pattern=r'^[0-9a-f]{64}$')]
Percent = Annotated[float, Field(ge=0, le=100)]
Scope = Literal['listing_attribute', 'image', 'staged_device_attribute']
FactField = Literal['model', 'storage_gb', 'battery_capacity_pct', 'carrier_lock', 'activation_lock', 'visible_crack', 'asking_price']


class Contract(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    schema_version: Literal['1.0'] = '1.0'


class Money(Contract):
    amount_minor: Annotated[int, Field(ge=0)]
    currency: Literal['USD']


class ModelFact(Contract):
    field: Literal['model']
    value: Text


class StorageFact(Contract):
    field: Literal['storage_gb']
    value: Annotated[int, Field(gt=0)]


class BatteryFact(Contract):
    field: Literal['battery_capacity_pct']
    value: Percent


class CarrierFact(Contract):
    field: Literal['carrier_lock']
    value: Literal['locked', 'unlocked']


class ActivationFact(Contract):
    field: Literal['activation_lock']
    value: bool


class CrackFact(Contract):
    field: Literal['visible_crack']
    value: bool


class PriceFact(Contract):
    field: Literal['asking_price']
    value: Money


Fact = Annotated[ModelFact | StorageFact | BatteryFact | CarrierFact | ActivationFact | CrackFact | PriceFact, Field(discriminator='field')]


class SourceFile(Contract):
    source_id: Identifier
    path: Text
    sha256: Sha256
    media_type: Literal['application/json', 'text/plain', 'image/png', 'image/jpeg']
    origin: Literal['team_created', 'licensed_snapshot']
    is_simulated: bool
    attribution: Text


class TextSpan(Contract):
    start: Annotated[int, Field(ge=0)]
    end: Annotated[int, Field(gt=0)]
    quote: Text

    @model_validator(mode='after')
    def ordered(self) -> Self:
        if self.end <= self.start:
            raise ValueError('text span must have end > start')
        return self


class BoundingBox(Contract):
    x: Annotated[int, Field(ge=0)]
    y: Annotated[int, Field(ge=0)]
    width: Annotated[int, Field(gt=0)]
    height: Annotated[int, Field(gt=0)]


class SourceLocator(Contract):
    source_id: Identifier
    json_pointer: str | None
    text_span: TextSpan | None
    bbox: BoundingBox | None


class ListingImage(Contract):
    image_id: Identifier
    source_id: Identifier
    view_type: Literal['front_screen', 'back', 'device_info', 'battery_settings', 'other']
    width: Annotated[int, Field(gt=0)]
    height: Annotated[int, Field(gt=0)]


class CanonicalListing(Contract):
    listing_id: Identifier
    snapshot_version: Identifier
    source_id: Identifier
    title: Text
    description: str | None
    asking_price: Money | None
    images: list[ListingImage]
    is_simulated: bool


class SellerClaim(Contract):
    claim_id: Identifier
    listing_id: Identifier
    fact: Fact
    source: SourceLocator
    extractor_version: Identifier
    is_simulated: bool


class TextEvidence(Contract):
    kind: Literal['text_evidence']
    evidence_id: Identifier
    listing_id: Identifier
    fact: Fact
    source: SourceLocator
    method: Literal['ocr', 'listing_field']
    scope: Scope
    association: Literal['staged_fixture', 'unverified']
    producer_version: Identifier
    execution_mode: Literal['fixture', 'live']
    is_simulated: bool


class VisualEvidence(Contract):
    kind: Literal['visual_evidence']
    evidence_id: Identifier
    listing_id: Identifier
    image_id: Identifier
    source: SourceLocator
    finding: Literal['crack', 'no_crack', 'abstain']
    scope: Literal['image']
    model_score: Annotated[float, Field(ge=0, le=1)] | None
    score_type: Literal['softmax_uncalibrated'] | None
    model_version: Identifier | None
    dataset_version: Identifier | None
    abstain_reason: Text | None
    execution_mode: Literal['fixture', 'live']
    is_simulated: bool

    @model_validator(mode='after')
    def complete_finding(self) -> Self:
        if self.finding == 'abstain':
            if self.abstain_reason is None or self.model_score is not None or self.score_type is not None:
                raise ValueError('abstain requires a reason and no score')
        elif None in (self.model_score, self.score_type, self.model_version, self.dataset_version) or self.abstain_reason is not None:
            raise ValueError('model finding requires score and versions, without an abstain reason')
        return self


class GuidelinePassage(Contract):
    kind: Literal['guideline']
    passage_id: Identifier
    source: SourceLocator
    url: Annotated[str, Field(pattern=r'^https://')]
    title: Text
    text: Text
    corpus_version: Identifier
    is_simulated: bool


class BuyerRequirements(Contract):
    model: Text | None
    minimum_storage_gb: Annotated[int, Field(gt=0)] | None
    minimum_battery_capacity_pct: Percent | None
    budget: Money | None
    require_carrier_unlocked: bool | None
    require_activation_lock_off: bool | None
    require_no_visible_crack: bool | None


class RequirementResult(Contract):
    field: FactField
    scope: Scope
    operator: Literal['eq', 'gte', 'lte']
    target: Fact
    observed: Fact | None
    evidence_status: Literal['SUPPORTED', 'CONFLICTING', 'UNKNOWN']
    requirement_status: Literal['MET', 'UNMET', 'UNKNOWN']
    evidence_ids: list[Identifier]
    claim_ids: list[Identifier]
    reason: Text

    @model_validator(mode='after')
    def consistent(self) -> Self:
        if self.target.field != self.field or (self.observed is not None and self.observed.field != self.field):
            raise ValueError('target and observation must match result field')
        if self.field == 'visible_crack' and self.scope != 'image':
            raise ValueError('visible crack findings are image scoped')
        if self.evidence_status != 'SUPPORTED' and self.requirement_status != 'UNKNOWN':
            raise ValueError('unknown or conflicting evidence cannot satisfy or fail a requirement')
        if self.evidence_status == 'SUPPORTED' and (not self.evidence_ids or self.observed is None):
            raise ValueError('SUPPORTED requires evidence and an observation')
        if self.evidence_status == 'CONFLICTING' and not (len(self.evidence_ids) >= 2 or self.evidence_ids and self.claim_ids):
            raise ValueError('CONFLICTING requires competing evidence or a claim and evidence')
        return self


class SellerReply(Contract):
    reply_id: Identifier
    listing_id: Identifier
    conversation_id: Identifier
    in_reply_to: Identifier
    source_id: Identifier
    message: Text
    attachments: list[ListingImage]
    is_simulated: bool


class ErrorDetail(Contract):
    code: Literal['invalid_input', 'missing_source', 'service_unavailable', 'invalid_model_output']
    message: Text
    field_path: str | None
    retryable: bool


class EvidenceBundle(Contract):
    bundle_id: Identifier
    revision: Annotated[int, Field(ge=1)]
    parent_bundle_id: Identifier | None
    listing: CanonicalListing
    buyer_requirements: BuyerRequirements
    sources: list[SourceFile]
    seller_claims: list[SellerClaim]
    text_evidence: list[TextEvidence]
    visual_evidence: list[VisualEvidence]
    guidelines: list[GuidelinePassage]
    replies: list[SellerReply]
    results: list[RequirementResult]
    errors: list[ErrorDetail]

    @model_validator(mode='after')
    def references(self) -> Self:
        groups = [self.sources, self.listing.images, self.seller_claims, self.text_evidence + self.visual_evidence,
                  self.guidelines, self.replies]
        keys = ['source_id', 'image_id', 'claim_id', 'evidence_id', 'passage_id', 'reply_id']
        for group, key in zip(groups, keys):
            ids = [getattr(item, key) for item in group]
            if len(ids) != len(set(ids)):
                raise ValueError(f'duplicate {key}')
        sources = {s.source_id: s for s in self.sources}
        images = {i.image_id: i for i in self.listing.images}
        claims = {c.claim_id: c for c in self.seller_claims}
        evidence = {e.evidence_id: e for e in self.text_evidence + self.visual_evidence}
        if set(claims) & set(evidence) or set(evidence) & {g.passage_id for g in self.guidelines}:
            raise ValueError('claim, evidence and guideline IDs must not overlap')
        if self.listing.source_id not in sources:
            raise ValueError('listing source is missing')
        if self.listing.is_simulated != sources[self.listing.source_id].is_simulated:
            raise ValueError('listing simulation flag differs from source')
        for image in self.listing.images:
            if image.source_id not in sources or not sources[image.source_id].media_type.startswith('image/'):
                raise ValueError(f'image {image.image_id} has no image source')
        for item in self.seller_claims + self.text_evidence + self.visual_evidence + self.replies:
            if item.listing_id != self.listing.listing_id:
                raise ValueError('cross-listing reference')
        for item in self.seller_claims + self.text_evidence + self.visual_evidence + self.guidelines:
            source = sources.get(item.source.source_id)
            if source is None or source.is_simulated != item.is_simulated:
                raise ValueError('missing source or inconsistent simulation flag')
        for claim in self.seller_claims:
            if claim.source.text_span is None:
                raise ValueError('seller claim requires an original text span')
        for item in self.text_evidence:
            if item.method == 'ocr' and (item.source.bbox is None or item.source.source_id not in {i.source_id for i in images.values()}):
                raise ValueError('OCR evidence requires a bounding box on a listing image')
            if item.method == 'listing_field' and (item.source.source_id != self.listing.source_id or item.scope != 'listing_attribute'):
                raise ValueError('listing field evidence must refer to the original listing with listing_attribute scope')
            if item.scope == 'staged_device_attribute' and (item.association != 'staged_fixture' or not item.is_simulated):
                raise ValueError('staged device evidence requires staged association and a simulation flag')
        for item in self.visual_evidence:
            image = images.get(item.image_id)
            if image is None or image.source_id != item.source.source_id:
                raise ValueError('visual evidence image reference is invalid')
            if item.finding != 'abstain' and image.view_type != 'front_screen':
                raise ValueError('crack finding requires a front_screen image')
        for reply in self.replies:
            source = sources.get(reply.source_id)
            if source is None or source.is_simulated != reply.is_simulated:
                raise ValueError('reply source or simulation flag is invalid')
            for attachment in reply.attachments:
                if images.get(attachment.image_id) != attachment:
                    raise ValueError('reply attachment is absent from listing images')
                if sources[attachment.source_id].is_simulated != reply.is_simulated:
                    raise ValueError('reply attachment simulation flag differs')
        for result in self.results:
            if len(result.evidence_ids) != len(set(result.evidence_ids)) or len(result.claim_ids) != len(set(result.claim_ids)):
                raise ValueError('duplicate result references')
            if any(i not in evidence for i in result.evidence_ids) or any(i not in claims for i in result.claim_ids):
                raise ValueError('result references missing evidence or claims')
            for evidence_id in result.evidence_ids:
                item = evidence[evidence_id]
                if item.scope != result.scope or (isinstance(item, TextEvidence) and item.fact.field != result.field):
                    raise ValueError('result references evidence for a different scope or field')
                if isinstance(item, VisualEvidence) and result.field != 'visible_crack':
                    raise ValueError('visual finding cannot support another attribute')
                if isinstance(item, VisualEvidence) and item.finding == 'abstain' and result.evidence_status == 'SUPPORTED':
                    raise ValueError('abstained visual evidence cannot support a fact')
            if any(claims[i].fact.field != result.field for i in result.claim_ids):
                raise ValueError('result references a claim for a different field')
        if (self.revision == 1) != (self.parent_bundle_id is None) or self.parent_bundle_id == self.bundle_id:
            raise ValueError('initial revision has no parent; subsequent revisions require a different parent')
        return self


SCHEMA_MODELS = (CanonicalListing, SellerClaim, TextEvidence, VisualEvidence, GuidelinePassage,
                 BuyerRequirements, RequirementResult, EvidenceBundle, SellerReply, ErrorDetail)

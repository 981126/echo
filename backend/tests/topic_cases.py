"""选题测试的有效归属链。"""

from sqlalchemy.orm import Session

from app.models.platform import Creator, CreatorAccount, PlatformPost


def topic_post(db: Session, owner: Creator | None = None, *, key: str = "main") -> PlatformPost:
    if owner is None:
        owner = Creator(kind="owner", name="本人", is_current=True)
        db.add(owner)
        db.flush()
    account = CreatorAccount(creator_id=owner.id, platform="douyin")
    db.add(account)
    db.flush()
    post = PlatformPost(account_id=account.id, platform="douyin", platform_post_id=key, title=f"作品 {key}")
    db.add(post)
    db.flush()
    return post

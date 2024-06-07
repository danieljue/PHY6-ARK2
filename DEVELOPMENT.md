
Switch to WSL
run this to build from source code, it will also re-download all the dependencies though.  Takes time.
Make sure you have internet access.

docker compose build --no-cache


Then to run in detached mode, 

docker compose up -d


As one command:

docker compose build --no-cache && docker compose up -d

Or using cache

docker compose build && docker compose up -d

https://www.youtube.com/watch?v=zkMRWDQV4Tg
docker build -t appimagename .
docker run -d -p 8000:8000 appimagename



Code for moving files in chrome inspector

// Custom :contains selector
function contains(selector, text) {
    const elements = document.querySelectorAll(selector);
    return Array.from(elements).filter(element => RegExp(text).test(element.textContent));
}

// Get all buttons with the text "Download now"
const downloadButtons = contains('button', 'Download now');

// Click each button with a delay of 1 second
downloadButtons.forEach((button, index) => {
    setTimeout(() => {
        button.click();
        console.log(`Clicked button with text: "${button.textContent}" and id: "${button.id}"`);
    }, index * 1000); // 1000 milliseconds = 1 second
});



# Mapping mount points to NFS
sudo apt update
sudo apt install nfs-utils (this fails, see https://ubuntuforums.org/showthread.php?t=1887256)
sudo apt update && sudo apt install nfs-common -y

sudo systemctl start rpc-statd 
sudo mkdir /mnt/ta
sudo mount -t nfs 192.0.2.11:/srv/archive/data /mnt/ta
or for a specific UID:
sudo mount -t nfs -o uid=1000 192.0.2.11:/srv/archive/data /mnt/ta


Needed to make TrueNas use nfs3, uid of archive on wsl and archive on nas match.

To force unmount 
sudo umount -f /mnt/ta
To see what is using a mount:
sudo lsof +D /mnt/ta


# Can't Log in?

ES won't start if it thinks there's not enough disk space.  You need to do the NFS mount in WSL above.

set -o allexport; source .env; set +o allexport

# when restarting from a cold wsl
Need to be on the ethernet connection, doesn't work well from WIFI

sudo systemctl start rpc-statd 
(mnt/ta dir was already created, now mount to it)
sudo mount -t nfs 192.0.2.11:/srv/archive/data /mnt/ta

(Start docker for desktop)
docker compose build && docker compose up



# Problem 2/26/2024
Most thumbnails do not show up in the UI
I went down the path of this being an NFS permissions error
Sure enough, some thumbnails/videos were owned by Nobody, some by root (id 3000?), some by archive (id 1000)
I went through and chowned everything to 3000:root and gave them rwx on everything.

Now NONE of the thumbnails or videos get shown.
In the browser these come up at error 404.
      
      Tried
      - HOST_UID=0
      - HOST_GID=0

      Tried
    - HOST_UID=3000
      - HOST_GID=0


      Tried:
      Change the channel thumbnails to archive:root (1000:root)
      Didn't help

      Tried removing any extra lines like allowed hosts and casting
      Changed ta host to just localhost

      Tried changing host uid gid to 0, 0

      Tried adding the TrueNAS archive user (uid 1000) to the full control on the acls for the ta dataset, recursive.

    Looked at old terminal log, where some files were archive:archive and 770 permissions
      Tried changing ownership of cache to 1000:1000, recursive


After trying many things, what seemed to make it work was dismounting the NFS share and remounting it using the standard sudo command.  The version of the command that specifies the UID did not work, WSL didn't think that option was valid.

One way I dug deeper:
Started the app with the docker compose command as usual.  Even if it sort of fails, we can get into an interactive shell.
By using docker-compose ps , I can get a list of running containers.

The using docker exec -it <container_id> sh, i.e.
docker exec -it tubearchivist sh

I was able to cd into the root of the container and poke around on the mounted nfs shares.  As of right now the cache is owned by 1000:1000 and the /youtube mount (ta/media) is owned by root:root 
Also whoami returns root.

At this point, the program works and all thumbnails show up, and I can watch the videos which are in the /youtube mount.

So far so good. 2024/02/27

One thing that might have happened is that directories were created during a time when NFS wasn't mounted correctly. on or about 2/26
Since it was left idle, it started grabbing thumbnails as it scanned for new videos.
It put these in an actual local directory under /mnt/ta instead of an nfs mount there.  When I noticed this earlier, I moved those cache directories by moving /mnt/ta to /mnt/data2, and then remaking /mnt/ta and re-doing the nfs mount.

One other thing I may have just noticed, is that when you have several WSL terminals open, they kind of behave like CMD prompts for environment variables.  One WSL terminal does not know that an NFS mount has happened.
New ones will.  I need to test this again to make sure it's true.



# Updating YT-DLP
Getting the nightly version
pip install -U --pre yt-dlp


# Problem 4/25/24:
mount.nfs: Protocol not supported
Make sure you're on the ethernet not wifi, restart rpc-statd (idk if that helped.)
Then sudo mount like before.  Takes a few minutes for it to work.
